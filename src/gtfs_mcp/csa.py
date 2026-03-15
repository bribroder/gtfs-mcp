import datetime
from typing import Dict, List, Set, Tuple

class Connection:
    __slots__ = ['dep_stop', 'arr_stop', 'dep_time', 'arr_time', 'trip_id']
    def __init__(self, dep_stop: str, arr_stop: str, dep_time: int, arr_time: int, trip_id: str):
        self.dep_stop = dep_stop
        self.arr_stop = arr_stop
        self.dep_time = dep_time
        self.arr_time = arr_time
        self.trip_id = trip_id

class CSA:
    def __init__(self, static_manager):
        self.static_manager = static_manager
        self.connections: List[Connection] = []
        self._build_timetable()

    def _parse_time(self, time_str: str) -> int:
        """Parse HH:MM:SS to seconds from midnight."""
        parts = time_str.split(':')
        if len(parts) != 3:
            return 0
        h, m, s = map(int, parts)
        return h * 3600 + m * 60 + s

    def _build_timetable(self):
        """Build connections from stop_times."""
        print("Building CSA timetable...")
        # Group stop_times by trip
        trips_stops = {}
        for st in self.static_manager.stop_times:
            trip_id = st["trip_id"]
            if trip_id not in trips_stops:
                trips_stops[trip_id] = []
            trips_stops[trip_id].append(st)

        conns = []
        for trip_id, stops in trips_stops.items():
            # Sort by stop_sequence
            stops.sort(key=lambda x: int(x["stop_sequence"]))
            for i in range(len(stops) - 1):
                dep = stops[i]
                arr = stops[i+1]

                # Resolve parent stations
                dep_stop = dep["stop_id"]
                dep_parent = self.static_manager.stops.get(dep_stop, {}).get("parent_station")
                if dep_parent:
                    dep_stop = dep_parent

                arr_stop = arr["stop_id"]
                arr_parent = self.static_manager.stops.get(arr_stop, {}).get("parent_station")
                if arr_parent:
                    arr_stop = arr_parent

                dep_time = self._parse_time(dep["departure_time"])
                arr_time = self._parse_time(arr["arrival_time"])

                conns.append(Connection(dep_stop, arr_stop, dep_time, arr_time, trip_id))

        # Sort descending by departure time for Profile CSA
        self.connections = sorted(conns, key=lambda c: c.dep_time, reverse=True)
        print(f"Built {len(self.connections)} connections (sorted descending).")

    def get_current_seconds(self) -> int:
        now = datetime.datetime.now()
        return now.hour * 3600 + now.minute * 60 + now.second

    def plan_route_profile(self, origin_stops: Set[str], dest_stops: Set[str], start_time: int, max_window_seconds: int = 3600) -> List[Connection]:
        """
        Run Profile Connection Scan Algorithm (pCSA).
        Returns a list of Pareto-optimal initial connections leaving from the origin_stops.
        """
        if not origin_stops or not dest_stops:
            return []

        end_time = start_time + max_window_seconds
        MAX_TIME = float('inf')

        # Find the start index in the descending array
        # We want connections that depart <= end_time
        # Since it's descending, we find the first connection where c.dep_time <= end_time
        start_idx = 0
        for i, c in enumerate(self.connections):
            if c.dep_time <= end_time:
                start_idx = i
                break

        # profiles[stop_id] = list of (departure_time, arrival_time at destination, Connection)
        # Because we iterate backwards in time (descending dep_time), the profiles will be
        # naturally sorted by dep_time descending as we append to them.
        profiles: Dict[str, List[Tuple[int, float, Connection]]] = {stop: [] for stop in self.static_manager.stops}

        # Earliest arrival at the destination for a given trip
        trip_reach: Dict[str, float] = {}

        # Scan connections backwards in time (forward through the descending array)
        for i in range(start_idx, len(self.connections)):
            c = self.connections[i]

            # Stop if we drop below the start window
            if c.dep_time < start_time:
                break

            # t1: Arrival time if we stay on the current trip
            t1 = trip_reach.get(c.trip_id, MAX_TIME)
            if c.arr_stop in dest_stops:
                t1 = min(t1, c.arr_time)

            # t2: Earliest arrival time if we transfer at c.arr_stop
            # Since profiles[c.arr_stop] is sorted by dep_time descending (because we build it going backwards),
            # we want the earliest arrival time among all profile entries where dep_time >= c.arr_time.
            # A simple linear scan from the start of the list is O(K), where K is the profile size (usually small).
            t2 = MAX_TIME
            arr_profile = profiles.get(c.arr_stop, [])
            for p_dep, p_arr, _ in arr_profile:
                if p_dep >= c.arr_time:
                    if p_arr < t2:
                        t2 = p_arr

            min_arr = min(t1, t2)

            # Update trip reach
            if min_arr != MAX_TIME:
                trip_reach[c.trip_id] = min_arr

                # Check Pareto domination for c.dep_stop
                # We want to add this to the profile if it dominates the existing entries.
                # A new entry (c.dep_time, min_arr) dominates an existing (p_dep, p_arr) if:
                # c.dep_time >= p_dep AND min_arr <= p_arr (strictly better in one)
                # Since we iterate strictly backwards in dep_time, c.dep_time <= p_dep for all existing entries.
                # Therefore, we can only add it if min_arr < p_arr of the *last added* (which has the smallest dep_time so far).
                # Actually, the Pareto frontier means we keep it if min_arr is strictly less than the
                # best arrival time we've seen so far for this stop (which, since dep_time is decreasing,
                # is simply the arrival time of the last element added to the profile, if any).
                dep_profile = profiles.get(c.dep_stop, [])
                if not dep_profile or min_arr < dep_profile[-1][1]:
                    dep_profile.append((c.dep_time, min_arr, c))

        # Collect the Pareto-optimal first-leg connections from the origins
        optimal_connections = []
        for origin in origin_stops:
            prof = profiles.get(origin, [])
            for p_dep, p_arr, conn in prof:
                optimal_connections.append(conn)

        return optimal_connections
