import datetime
from typing import Dict, List, Optional, Set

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

        self.connections = sorted(conns, key=lambda c: c.dep_time)
        print(f"Built {len(self.connections)} connections.")

    def get_current_seconds(self) -> int:
        now = datetime.datetime.now()
        return now.hour * 3600 + now.minute * 60 + now.second

    def plan_route(self, origin_stops: Set[str], dest_stops: Set[str], start_time: int, max_window_seconds: int = 3600) -> Optional[List[Connection]]:
        """
        Run Connection Scan Algorithm.
        Returns the sequence of connections forming the fastest path.
        """
        if not origin_stops or not dest_stops:
            return None

        # Earliest arrival time at each stop
        earliest_arrival: Dict[str, float] = {}
        # The connection that got us to the stop
        in_connection: Dict[str, Connection] = {}

        MAX_TIME = float('inf')

        # Initialize
        for stop in self.static_manager.stops:
            earliest_arrival[stop] = MAX_TIME

        for origin in origin_stops:
            earliest_arrival[origin] = start_time

        end_time = start_time + max_window_seconds

        # Find start index in sorted connections
        # Binary search could be used, but sequential is fine for now
        start_idx = 0
        for i, c in enumerate(self.connections):
            if c.dep_time >= start_time:
                start_idx = i
                break

        # Scan connections
        for i in range(start_idx, len(self.connections)):
            c = self.connections[i]

            # Stop if we exceed the time window
            if c.dep_time > end_time:
                break

            # If we can reach the departure stop in time for this connection
            # And it improves the arrival time at the destination stop
            if earliest_arrival.get(c.dep_stop, MAX_TIME) <= c.dep_time and \
               c.arr_time < earliest_arrival.get(c.arr_stop, MAX_TIME):
                earliest_arrival[c.arr_stop] = c.arr_time
                in_connection[c.arr_stop] = c

        # Find the best destination stop
        best_dest = None
        best_arr_time = MAX_TIME
        for dest in dest_stops:
            if earliest_arrival.get(dest, MAX_TIME) < best_arr_time:
                best_arr_time = earliest_arrival[dest]
                best_dest = dest

        if not best_dest or best_arr_time == MAX_TIME:
            return None

        # Reconstruct path
        path = []
        curr = best_dest
        while curr not in origin_stops:
            conn = in_connection.get(curr)
            if not conn:
                break
            path.append(conn)
            curr = conn.dep_stop

        return path[::-1]
