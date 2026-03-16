import csv
import datetime
import io
import math
import zipfile
from collections import defaultdict
from typing import Dict, List, Optional, Set

import httpx

class GTFSStaticManager:
    def __init__(self, static_url: str, api_key: str):
        self.static_url = static_url
        self.api_key = api_key

        # In-memory datasets
        self.stops: Dict[str, Dict] = {}
        self.routes: Dict[str, Dict] = {}
        self.trips: Dict[str, Dict] = {}
        self.stop_times: List[Dict] = []
        self.calendar: Dict[str, Dict] = {}
        self.calendar_dates: Dict[str, List[Dict]] = defaultdict(list)

        # Mappings
        self.route_stops: Dict[str, Set[str]] = defaultdict(set)
        self.stop_name_to_ids: Dict[str, List[str]] = defaultdict(list)
        self.parent_to_children: Dict[str, List[str]] = defaultdict(list)

    def load(self):
        print(f"Downloading GTFS static data from {self.static_url}...")
        headers = {}
        if self.api_key:
            headers["api_key"] = self.api_key

        with httpx.Client() as client:
            response = client.get(self.static_url, headers=headers, follow_redirects=True)
            response.raise_for_status()

        print("Parsing GTFS static data...")
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            self._parse_routes(z)
            self._parse_stops(z)
            self._parse_trips(z)
            self._parse_stop_times(z)
            self._parse_calendar(z)
            self._parse_calendar_dates(z)

        self._build_indexes()
        print(f"Loaded {len(self.stops)} stops, {len(self.routes)} routes.")

    def _parse_csv_file(self, z: zipfile.ZipFile, filename: str) -> List[Dict]:
        if filename not in z.namelist():
            return []

        with z.open(filename) as f:
            content = f.read().decode('utf-8-sig') # Handle BOM
            reader = csv.DictReader(io.StringIO(content))
            return list(reader)

    def _parse_stops(self, z: zipfile.ZipFile):
        for row in self._parse_csv_file(z, "stops.txt"):
            stop_id = row["stop_id"]
            self.stops[stop_id] = {
                "stop_id": stop_id,
                "stop_name": row["stop_name"],
                "stop_lat": float(row["stop_lat"]),
                "stop_lon": float(row["stop_lon"]),
                "location_type": row.get("location_type", "0"),
                "parent_station": row.get("parent_station", "")
            }
            # Only index parent stations and stops without parents
            if row.get("location_type") == "1" or not row.get("parent_station"):
                self.stop_name_to_ids[row["stop_name"].lower()].append(stop_id)

            # Map parent to children for realtime lookup
            if row.get("parent_station"):
                self.parent_to_children[row["parent_station"]].append(stop_id)

    def _parse_routes(self, z: zipfile.ZipFile):
        for row in self._parse_csv_file(z, "routes.txt"):
            self.routes[row["route_id"]] = {
                "route_id": row["route_id"],
                "route_short_name": row.get("route_short_name", ""),
                "route_long_name": row.get("route_long_name", ""),
                "route_type": row["route_type"]
            }

    def _parse_trips(self, z: zipfile.ZipFile):
        for row in self._parse_csv_file(z, "trips.txt"):
            self.trips[row["trip_id"]] = {
                "trip_id": row["trip_id"],
                "route_id": row["route_id"],
                "service_id": row["service_id"],
                "direction_id": row.get("direction_id", "0"),
                "trip_headsign": row.get("trip_headsign", "")
            }

    def _parse_stop_times(self, z: zipfile.ZipFile):
        self.stop_times = self._parse_csv_file(z, "stop_times.txt")

    def _parse_calendar(self, z: zipfile.ZipFile):
        for row in self._parse_csv_file(z, "calendar.txt"):
            self.calendar[row["service_id"]] = {
                "service_id": row["service_id"],
                "monday": row["monday"],
                "tuesday": row["tuesday"],
                "wednesday": row["wednesday"],
                "thursday": row["thursday"],
                "friday": row["friday"],
                "saturday": row["saturday"],
                "sunday": row["sunday"],
                "start_date": row["start_date"],
                "end_date": row["end_date"],
            }

    def _parse_calendar_dates(self, z: zipfile.ZipFile):
        for row in self._parse_csv_file(z, "calendar_dates.txt"):
            self.calendar_dates[row["service_id"]].append({
                "service_id": row["service_id"],
                "date": row["date"],
                "exception_type": row["exception_type"],  # 1 = added, 2 = removed
            })

    def _build_indexes(self):
        for st in self.stop_times:
            trip_id = st["trip_id"]
            stop_id = st["stop_id"]
            trip = self.trips.get(trip_id)
            if trip:
                route_id = trip["route_id"]
                # Resolve parent station
                stop = self.stops.get(stop_id)
                if stop and stop.get("parent_station"):
                    stop_id = stop["parent_station"]
                self.route_stops[route_id].add(stop_id)

    def get_stations_by_route(self, route_short_name: str) -> List[Dict]:
        """Find stations for a route (e.g., 'Red', 'Blue')."""
        target_route_id = None
        for route in self.routes.values():
            if route["route_short_name"].lower() == route_short_name.lower() or \
               route_short_name.lower() in route["route_long_name"].lower():
                target_route_id = route["route_id"]
                break

        if not target_route_id:
            return []

        stop_ids = self.route_stops.get(target_route_id, set())

        stations = []
        for sid in stop_ids:
            if sid in self.stops:
                 stations.append(self.stops[sid])
        return stations

    def get_station_by_name(self, name: str) -> List[Dict]:
        """Find station(s) matching exactly or partially by name."""
        name_lower = name.lower()
        exact_match = self.stop_name_to_ids.get(name_lower)
        if exact_match:
            return [self.stops[sid] for sid in exact_match]

        # Try partial match
        results = []
        for stop_name, sids in self.stop_name_to_ids.items():
            if name_lower in stop_name:
                results.extend([self.stops[sid] for sid in sids])
        return results

    def get_closest_station(self, lat: float, lon: float) -> Optional[Dict]:
        """Haversine distance to find closest stop."""
        closest = None
        min_dist = float('inf')

        for stop in self.stops.values():
            # Consider only parent stations or stops without parent
            if stop.get("location_type") != "1" and stop.get("parent_station"):
                continue

            dist = self._haversine(lat, lon, stop["stop_lat"], stop["stop_lon"])
            if dist < min_dist:
                min_dist = dist
                closest = stop

        return closest

    def get_all_child_stops(self, stop_ids: List[str]) -> List[str]:
        """Returns the original stop_ids plus any child stops if they are parent stations."""
        all_stops = set(stop_ids)
        for sid in stop_ids:
            if sid in self.parent_to_children:
                all_stops.update(self.parent_to_children[sid])
        return list(all_stops)

    def _haversine(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        R = 6371  # Earth radius in km
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = math.sin(dlat/2) * math.sin(dlat/2) + \
            math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * \
            math.sin(dlon/2) * math.sin(dlon/2)
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
        return R * c

    def get_active_services(self, target_date: datetime.date) -> Set[str]:
        """Returns the set of service_ids active on the target date."""
        active_services = set()
        date_str = target_date.strftime("%Y%m%d")
        day_of_week = target_date.strftime("%A").lower()  # e.g. "monday"

        # Check regular calendar
        for service_id, cal in self.calendar.items():
            start_date = cal["start_date"]
            end_date = cal["end_date"]

            if start_date <= date_str <= end_date:
                if cal[day_of_week] == "1":
                    active_services.add(service_id)

        # Check calendar_dates (exceptions)
        for service_id, exceptions in self.calendar_dates.items():
            for exception in exceptions:
                if exception["date"] == date_str:
                    if exception["exception_type"] == "1":  # Added
                        active_services.add(service_id)
                    elif exception["exception_type"] == "2":  # Removed
                        active_services.discard(service_id)

        return active_services
