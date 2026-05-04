import datetime
import requests
import logging
import hashlib
from cachetools import TTLCache, cached, cachedmethod

# Handle imports for both standalone and Home Assistant contexts
try:
    from .classes.micro_inverter import Microinverter
    from .classes.solar_module import SolarModule
    from .classes.station import Station
    from .parsers import ProtobufParser
except ImportError:
    from classes.micro_inverter import Microinverter
    from classes.solar_module import SolarModule
    from classes.station import Station
    from parsers import ProtobufParser

_LOGGER = logging.getLogger(__name__)

# Module-level cache for login tokens only (shared reuse across instances is intentional)
_token_cache = TTLCache(maxsize=100, ttl=300)


class HoymilesClient:
    """
    Client for interacting with Hoymiles S-Cloud API.

    Supports both regular user accounts and installer accounts that manage
    multiple customer sites. Installer detection is automatic via API probe.
    """

    def __init__(self, username, password, base_url):
        """Initialize the Hoymiles client with credentials and base URL."""
        _LOGGER.debug("Initializing HoymilesClient")

        self.username = username
        self.password = password
        self.base_url = base_url

        # API endpoint URIs
        self.uris = {
            "login": "iam/pub/0/auth/login",
            "user_info": "iam/api/1/user/me",
            "count_station_data": "pvm-data/api/0/station/data/count_station_real_data",
            "find": "pvm/api/0/station/find",
            "select_by_station": "pvm/api/0/dev/micro/select_by_station",
            "micro_find": "pvm/api/0/dev/micro/find",
            "module_details": "pvm-data/api/0/module/data/find_details",
            "select_all_arrays": "pvm/api/0/dev/array_v3/select_all",
            "down_module_day_data": "pvm-data/api/0/module/data/down_module_day_data",
            "down_station_day_data": "pvm-data/api/0/station/down_station_day_data",
            "select_device_of_tree": "pvm/api/0/station/select_device_of_tree",
            "station_list": "pvm/api/0/station/select_by_page",
            "dtu_list": "pvm/api/0/dev/dtu/select_by_page",
            "micro_list": "pvm/api/0/dev/micro/select_by_page",
            "customer_list": "pvm/api/0/customer/select_by_page",
            "ess_list": "pvm/api/0/dev/ess/select_by_station",
            "station_work_mode": "pvm/api/0/station/get_work_mode",
        }

        self.token = None

        # Per-instance caches to avoid cross-instance cache pollution
        self._cache = TTLCache(maxsize=100, ttl=300)
        self._installer_cache = TTLCache(maxsize=1, ttl=3600)

    # ============================================================================
    # HTTP HELPER METHODS
    # ============================================================================

    def _post_request(self, uri, payload=None, headers=None, use_auth=True, binary=False, response_type='json'):
        """Helper method to make POST requests."""
        url = f"{self.base_url}{uri}"
        if headers is None:
            headers = {"Content-Type": "application/json"}
        if use_auth:
            if self.token:
                headers["Authorization"] = self.token
            else:
                raise Exception("Token is not set. Please authenticate first.")

        _LOGGER.debug(f"POST Request URL: {url}")
        _LOGGER.debug(f"POST Request Payload: {payload}")

        response = requests.post(url, json=payload, headers=headers)

        try:
            _LOGGER.debug(f"Response Status Code: {response.status_code}")
            response.raise_for_status()

            if response_type == 'protobuf' and binary:
                parser = ProtobufParser(response.content)
                _LOGGER.debug("API Response: %s - Protobuf data received", response.status_code)
                return parser

            try:
                response_data = response.json()
                _LOGGER.debug("API Response: %s - Success", response.status_code)
                return response_data
            except ValueError:
                _LOGGER.error("Failed to parse response as JSON")
                return None
        except requests.exceptions.RequestException as e:
            _LOGGER.warning("API Response: Request failed - %s", str(e))
            raise
        except Exception as e:
            _LOGGER.warning("API Response: Unexpected error - %s", str(e))
            raise

    def _put_request(self, uri, payload=None, headers=None):
        """Helper method to make PUT requests."""
        url = f"{self.base_url}{uri}"
        if headers is None:
            headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = self.token
        else:
            raise Exception("Token is not set. Please authenticate first.")

        _LOGGER.debug(f"PUT Request URL: {url}")
        _LOGGER.debug(f"PUT Request Payload: {payload}")

        response = requests.post(url, json=payload, headers=headers)
        response.raise_for_status()

        try:
            response_data = response.json()
            _LOGGER.debug("API Response: %s - Success", response.status_code)
            return response_data
        except ValueError:
            _LOGGER.error("Failed to parse response as JSON")
            return None

    def _fetch_all_pages(self, uri, payload_base, page_size=100):
        """Fetch all pages from a paginated endpoint, returning a combined list."""
        results = []
        page = 1
        while True:
            payload = {**payload_base, "page": page, "page_size": page_size}
            response = self._post_request(uri, payload=payload)
            if not response:
                break
            page_data = response.get("data", {})
            items = page_data.get("list", [])
            results.extend(items)
            total = page_data.get("total", len(items))
            if not items or len(results) >= total:
                break
            page += 1
        return results

    # ============================================================================
    # AUTHENTICATION METHODS
    # ============================================================================

    def get_password_hash(self):
        password = self.password.encode('utf-8')
        return hashlib.md5(password).hexdigest()

    @cached(cache=_token_cache)
    def get_token(self, username, password):
        payload = {
            "user_name": username,
            "password": password,
        }
        _LOGGER.debug(f"Payload for get_token: {payload}")
        return self._post_request(self.uris['login'], payload=payload, use_auth=False)

    def login(self):
        """Authenticate with Hoymiles S-Cloud and retrieve a token."""
        _LOGGER.warning("Logging into Hoymiles S-Cloud for user: %s", self.username)
        response_data = self.get_token(username=self.username, password=self.get_password_hash())
        if response_data and "data" in response_data and "token" in response_data["data"]:
            self.token = response_data["data"]["token"]
            _LOGGER.warning("Successfully authenticated with Hoymiles S-Cloud")
            return True
        else:
            _LOGGER.error("Login failed: Token not found in response")
            raise Exception("Login failed: Token not found in response")

    # ============================================================================
    # INSTALLER / CUSTOMER METHODS
    # ============================================================================

    @cachedmethod(lambda self: self._installer_cache)
    def is_installer_account(self):
        """Detect installer account by probing the customer list endpoint."""
        try:
            response = self._post_request(
                self.uris['customer_list'],
                payload={"page": 1, "page_size": 1},
            )
            if not response:
                return False
            items = response.get("data", {}).get("list", [])
            result = len(items) > 0
            _LOGGER.warning(
                "Hoymiles account type: %s",
                "installer (multiple customers)" if result else "regular user"
            )
            return result
        except Exception as e:
            _LOGGER.debug("Customer probe failed (regular account assumed): %s", e)
            return False

    @cachedmethod(lambda self: self._cache)
    def get_customers(self):
        """Fetch all customers managed by this installer account."""
        return self._fetch_all_pages(self.uris['customer_list'], {})

    def get_stations_for_customer(self, customer_id):
        """Fetch all stations belonging to a specific customer."""
        return self._fetch_all_pages(
            self.uris['station_list'],
            {"customer_id": customer_id},
        )

    def get_all_stations(self):
        """Return all accessible stations as a flat list.

        For installer accounts, aggregates stations across all customers and
        injects _customer_id/_customer_name metadata into each station dict.
        For regular accounts, returns the account's own stations.
        """
        if self.is_installer_account():
            all_stations = []
            for customer in self.get_customers():
                cid = customer.get("id")
                cname = customer.get("name", "Unknown Customer")
                stations = self.get_stations_for_customer(cid)
                for s in stations:
                    s["_customer_id"] = cid
                    s["_customer_name"] = cname
                all_stations.extend(stations)
            _LOGGER.warning(
                "Installer account: found %d station(s) across %d customer(s)",
                len(all_stations), len(self.get_customers())
            )
            return all_stations
        else:
            return self._fetch_all_pages(self.uris['station_list'], {})

    # ============================================================================
    # DATA FETCHING METHODS
    # ============================================================================

    @cachedmethod(lambda self: self._cache)
    def select_by_station(self, station_id):
        """Select microinverters by station ID."""
        payload = {
            "sid": station_id,
            "page": 1,
            "page_size": 1000,
            "show_warn": 0
        }
        response = self._post_request(self.uris['select_by_station'], payload=payload)
        return response.get("data", {})

    @cachedmethod(lambda self: self._cache)
    def micro_find(self, micro_id, station_id):
        """Find a microinverter by its ID."""
        payload = {
            "id": micro_id,
            "sid": station_id,
        }
        response = self._post_request(self.uris['micro_find'], payload=payload)
        return response.get('data', {})

    @cachedmethod(lambda self: self._cache)
    def module_details(self, station_id, micro_id, micro_sn, port, time):
        """Retrieve module details by its ID."""
        payload = {
            "sid": station_id,
            "mi_id": micro_id,
            "mi_sn": micro_sn,
            "port": port,
            "time": time,
            "warn_code": 1,
        }
        response = self._post_request(self.uris['module_details'], payload=payload)
        return response.get('data', {})

    @cachedmethod(lambda self: self._cache)
    def get_user_info(self):
        """Retrieve user information from Hoymiles S-Cloud."""
        return self._post_request(self.uris['user_info'])

    def select_by_page(self, type):
        """List devices by type with full pagination support."""
        uri_map = {
            "station": self.uris['station_list'],
            "dtu": self.uris['dtu_list'],
            "micro": self.uris['micro_list'],
        }
        uri = uri_map.get(type)
        if not uri:
            raise ValueError(f"Invalid type for select_by_page: {type}")
        return self._fetch_all_pages(uri, {})

    def count_station_real_data(self, id):
        """Get station real data response (backward-compatible wrapper)."""
        _LOGGER.debug(f"Getting count of station real data for ID: {id}")
        return {"data": self.get_station_realtime_data(id)}

    @cachedmethod(lambda self: self._cache)
    def findStation(self, sid):
        """Find a station by its ID."""
        payload = {"id": sid}
        response = self._post_request(self.uris['find'], payload=payload)
        return response.get('data', {})

    def down_module_day_data(self, sid, date):
        """Download module day data for a specific date."""
        payload = {
            "sid": sid,
            "date": date,
        }
        return self._post_request(
            self.uris['down_module_day_data'],
            payload=payload,
            response_type='protobuf',
            binary=True,
        )

    @cachedmethod(lambda self: self._cache)
    def select_device_of_tree(self, station_id):
        """Get device tree for a station including DTU and microinverters."""
        payload = {"id": station_id}
        response = self._post_request(self.uris['select_device_of_tree'], payload=payload)
        return response.get('data', [])

    # Device type codes seen in select_device_of_tree responses
    # Type 1 = DTU, Type 2 = Microinverter, Type 3/4 = ESS/Battery (varies by firmware)
    _BATTERY_DEVICE_TYPES = {3, 4, 14}

    # Operation mode integer → human-readable label
    OPERATION_MODE_MAP = {
        0: "Self-Consumption",
        1: "Feed-in Priority",
        2: "Backup",
        3: "Peak Shaving",
        4: "Time of Use",
    }

    # Battery work mode integer → human-readable label
    BATTERY_MODE_MAP = {
        0: "Standby",
        1: "Charging",
        2: "Discharging",
        3: "Fault",
        4: "Offline",
    }

    @cachedmethod(lambda self: self._cache)
    def get_battery_devices(self, station_id):
        """Return ESS/battery device list for a station.

        Tries the dedicated ESS endpoint first; falls back to parsing the
        device tree for any device whose type matches known battery codes.
        Returns an empty list when no battery is present.
        """
        # Try dedicated ESS endpoint
        try:
            payload = {"sid": station_id, "page": 1, "page_size": 100}
            response = self._post_request(self.uris['ess_list'], payload=payload)
            if response:
                devices = response.get("data", {}).get("list", [])
                if devices:
                    _LOGGER.debug("Station %s: found %d ESS device(s) via ESS endpoint", station_id, len(devices))
                    return devices
        except Exception as e:
            _LOGGER.debug("ESS endpoint not available for station %s: %s", station_id, e)

        # Fall back to device tree inspection
        try:
            tree_data = self.select_device_of_tree(station_id)
            batteries = [
                d for d in tree_data
                if d.get("type") in self._BATTERY_DEVICE_TYPES
            ]
            _LOGGER.debug("Station %s: found %d battery device(s) via device tree", station_id, len(batteries))
            return batteries
        except Exception as e:
            _LOGGER.debug("Device tree battery check failed for station %s: %s", station_id, e)

        return []

    def station_has_battery(self, station_id):
        """Return True if the station has at least one ESS/battery device."""
        return len(self.get_battery_devices(station_id)) > 0

    @cachedmethod(lambda self: self._cache)
    def get_station_realtime_data(self, station_id):
        """Return the full real-time data dict for a station.

        Exposes all fields returned by count_station_real_data including battery,
        grid, load, and operation-mode fields when available.
        Known fields: real_power, today_eq, total_eq, capacitor,
        load (W), on_grid_power (W), battery_power (W), battery_soc (%),
        work_mode (int), battery_mode (int).
        """
        _LOGGER.debug("Getting realtime data for station %s", station_id)
        payload = {"sid": station_id}
        response = self._post_request(self.uris['count_station_data'], payload=payload)
        if response:
            data = response.get("data", {})
            _LOGGER.debug("Station %s realtime data keys: %s", station_id, list(data.keys()))
            return data
        return {}

    @cachedmethod(lambda self: self._cache)
    def get_station_work_mode(self, station_id):
        """Return the station work/operation mode integer, or None if unavailable.

        Tries a dedicated work-mode endpoint first; falls back to reading
        work_mode from findStation config.
        """
        # Try dedicated endpoint
        try:
            payload = {"sid": station_id}
            response = self._post_request(self.uris['station_work_mode'], payload=payload)
            if response:
                mode = response.get("data", {}).get("work_mode")
                if mode is not None:
                    return int(mode)
        except Exception:
            pass

        # Fall back to station config
        try:
            station = self.findStation(station_id)
            config = station.get("config", {})
            mode = config.get("work_mode") or config.get("mode")
            if mode is not None:
                return int(mode)
        except Exception:
            pass

        return None

    def parse_dtu_info(self, tree_data):
        """Parse DTU information from select_device_of_tree response."""
        dtu_list = []
        for device in tree_data:
            if device.get('type') == 1:
                dtu_info = {
                    'id': device.get('id'),
                    'sn': device.get('sn'),
                    'model_no': device.get('model_no'),
                    'connect': device.get('warn_data', {}).get('connect', False),
                    'soft_ver': device.get('soft_ver'),
                    'hard_ver': device.get('hard_ver'),
                    'microinverters': [child.get('id') for child in device.get('children', [])]
                }
                dtu_list.append(dtu_info)
        return dtu_list

    # ============================================================================
    # CONTROL OPERATIONS
    # ============================================================================

    def turn_off_microinverter(self, dev_sn, dev_type, dtu_sn):
        """Turn off the microinverter. [UNUSED]"""
        self.put_command(7, dev_sn, 3, dtu_sn)

    def set_power_limit(self, sid, power_limit):
        """Set the power limit for a microinverter."""
        power_limit = min(100, max(5, int(power_limit)))
        payload = {
            "action": 8,
            "data": {
                "sid": sid,
                "power_limit": power_limit,
                "enable": 1
            }
        }
        _LOGGER.debug(f"Setting power limit for SID {sid} to {power_limit}%")
        uri = 'pvm-ctl/api/0/dev/command/put'
        return self._put_request(uri, payload=payload)

    # ============================================================================
    # SYSTEM MAPPING AND DATA PROCESSING
    # ============================================================================

    def map_system(self, customer_id=None, customer_name=None):
        """Build a hierarchical system map for a set of stations.

        When customer_id is provided, fetches stations for that customer only
        (installer mode). Otherwise fetches all stations for the account.
        """
        if customer_id is not None:
            stations_raw = self.get_stations_for_customer(customer_id)
        else:
            stations_raw = self.select_by_page("station")

        system = []
        if not stations_raw:
            _LOGGER.warning("No stations found.")
            return system

        for station_data in stations_raw:
            station = Station(
                station_data.get("id"),
                station_data.get("name"),
                customer_id=customer_id,
                customer_name=customer_name,
            )

            try:
                tree_data = self.select_device_of_tree(station.station_id)
                dtus = self.parse_dtu_info(tree_data)
                station.set_dtus(dtus)
                _LOGGER.debug(f"Found {len(dtus)} DTU(s) for station {station.station_id}")
            except Exception as e:
                _LOGGER.warning(f"Could not fetch DTU info for station {station.station_id}: {e}")

            microinverters = self.select_by_station(station.station_id)
            if not microinverters:
                _LOGGER.warning(f"No microinverters found for station ID {station.station_id}.")
                continue

            for micro_data in microinverters.get("list", []):
                micro_id = micro_data.get("id")
                sn = micro_data.get("sn")
                microinverter = Microinverter(micro_id, sn)
                station.add_microinverter(microinverter)

                micro_details = self.micro_find(micro_id, station.station_id)
                for port_info in micro_details.get("layout_list", []):
                    module_id = f"{sn}-{port_info.get('port')}"
                    port = port_info.get("port")
                    x = port_info.get("x")
                    y = port_info.get("y")
                    solar_module = SolarModule(module_id, port, x, y)
                    microinverter.add_module(solar_module)

            system.append(station)
        return system

    def map_system_all(self):
        """Build a complete system map for all accessible stations.

        For installer accounts, iterates all customers and builds a combined
        system list. For regular accounts, delegates to map_system().
        """
        if self.is_installer_account():
            full_system = []
            customers = self.get_customers()
            _LOGGER.warning("Building system map for %d customer(s)", len(customers))
            for customer in customers:
                cid = customer.get("id")
                cname = customer.get("name", "Unknown Customer")
                _LOGGER.debug("Mapping customer: %s (%s)", cname, cid)
                customer_system = self.map_system(customer_id=cid, customer_name=cname)
                full_system.extend(customer_system)
            return full_system
        else:
            return self.map_system()

    def fill_system_data(self, system, date=None):
        """Fill system hierarchy with actual performance data for a given date."""
        if date is None:
            date = datetime.datetime.now().strftime("%Y-%m-%d")
        _LOGGER.debug(f"Filling system data for date: {date}")
        for station in system:
            sid = station.station_id
            data = self.down_module_day_data(sid, date)
            station.set_data(data)
