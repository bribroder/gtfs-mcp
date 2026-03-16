import datetime
from typing import Dict, List, Set, Tuple

from dataclasses import dataclass

class Connection:
    __slots__ = ['dep_stop', 'arr_stop', 'dep_time', 'arr_time', 'trip_id', 'service_id']
    def __init__(self, dep_stop: str, arr_stop: str, dep_time: int, arr_time: int, trip_id: str, service_id: str):
        self.dep_stop = dep_stop
        self.arr_stop = arr_stop
        self.dep_time = dep_time
        self.arr_time = arr_time
        self.trip_id = trip_id
        self.service_id = service_id

@dataclass
class JourneyLeg:
    trip_id: str
    route_name: str
    headsign: str
    dep_stop: str
    arr_stop: str
    dep_time: int
    arr_time: int

@dataclass
class Journey:
    legs: List[JourneyLeg]
    dep_time: int
    arr_time: int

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

                service_id = self.static_manager.trips.get(trip_id, {}).get("service_id", "")
                conns.append(Connection(dep_stop, arr_stop, dep_time, arr_time, trip_id, service_id))

        # Sort descending by departure time for Profile CSA
        self.connections = sorted(conns, key=lambda c: c.dep_time, reverse=True)
        print(f"Built {len(self.connections)} connections (sorted descending).")

    def get_current_seconds(self) -> int:
        now = datetime.datetime.now()
        return now.hour * 3600 + now.minute * 60 + now.second

    def plan_route_profile(
        self,
        origin_stops: Set[str],
        dest_stops: Set[str],
        start_time: int,
        max_window_seconds: int = 3600,
        active_services: Set[str] = None
    ) -> List[Connection]:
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
        start_idx = 0
        for i, c in enumerate(self.connections):
            if c.dep_time <= end_time:
                start_idx = i
                break

        # profiles[stop_id] = list of (departure_time, arrival_time at destination, Connection)
        profiles: Dict[str, List[Tuple[int, float, Connection]]] = {stop: [] for stop in self.static_manager.stops}

        # Earliest arrival at the destination for a given trip
        trip_reach: Dict[str, float] = {}

        for i in range(start_idx, len(self.connections)):
            c = self.connections[i]

            if c.dep_time < start_time:
                break

            if active_services and c.service_id not in active_services:
                continue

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

        optimal_connections = []
        for origin in origin_stops:
            prof = profiles.get(origin, [])
            for p_dep, p_arr, conn in prof:
                optimal_connections.append(conn)

        return optimal_connections

    def plan_trip(
        self,
        origin_stops: Set[str],
        dest_stops: Set[str],
        target_time: int,
        active_services: Set[str],
        query_type: str = "depart_at",
        max_window_seconds: int = 7200,
    ) -> List[Journey]:
        """
        Plans a trip, returning complete paths (Journeys).
        query_type: 'depart_at' or 'arrive_by'.
        """
        if not origin_stops or not dest_stops:
            return []

        MAX_TIME = float('inf')

        # Calculate time bounds
        if query_type == "depart_at":
            start_time = target_time
            end_time = target_time + max_window_seconds
        else:  # arrive_by
            start_time = max(0, target_time - max_window_seconds)
            end_time = target_time

        # Find start index in the descending array (depart <= end_time)
        start_idx = 0
        for i, c in enumerate(self.connections):
            if c.dep_time <= end_time:
                start_idx = i
                break

        # profiles[stop_id] = list of (dep_time, arr_time, enter_connection, exit_connection)
        # We store the enter and exit connection for the trip leg to trace paths later
        profiles: Dict[str, List[Tuple[int, float, Connection, Connection]]] = {stop: [] for stop in self.static_manager.stops}

        # trip_reach: trip_id -> (arrival_time, exit_connection)
        trip_reach: Dict[str, Tuple[float, Connection]] = {}

        for i in range(start_idx, len(self.connections)):
            c = self.connections[i]

            if c.dep_time < start_time:
                break

            if active_services and c.service_id not in active_services:
                continue

            # Check if this connection ends at a destination
            t1 = MAX_TIME
            exit_c1 = None
            if c.arr_stop in dest_stops:
                t1 = c.arr_time
                exit_c1 = c

            # Or if it continues on the same trip to a destination / transfer
            if c.trip_id in trip_reach:
                trip_arr, trip_exit = trip_reach[c.trip_id]
                if trip_arr < t1:
                    t1 = trip_arr
                    exit_c1 = trip_exit

            # t2: Earliest arrival time if we transfer at c.arr_stop
            t2 = MAX_TIME
            exit_c2 = None
            arr_profile = profiles.get(c.arr_stop, [])
            for p_dep, p_arr, p_enter_c, p_exit_c in arr_profile:
                if p_dep >= c.arr_time:
                    if p_arr < t2:
                        t2 = p_arr
                        exit_c2 = c # the exit for the current leg is c

            min_arr = min(t1, t2)
            exit_c = exit_c1 if min_arr == t1 else exit_c2

            if min_arr != MAX_TIME and exit_c is not None:
                trip_reach[c.trip_id] = (min_arr, exit_c)

                dep_profile = profiles.get(c.dep_stop, [])
                if not dep_profile or min_arr < dep_profile[-1][1]:
                    dep_profile.append((c.dep_time, min_arr, c, exit_c))

        # Extract Journeys
        journeys = []
        # For "arrive_by", we actually might want to pick the latest departures
        # but the profile inherently stores pareto optimal (dep, arr) pairs.

        all_options = []
        for origin in origin_stops:
            prof = profiles.get(origin, [])
            for p_dep, p_arr, p_enter, p_exit in prof:
                if query_type == "arrive_by" and p_arr > target_time:
                    continue # Arrives too late
                all_options.append((p_dep, p_arr, p_enter, p_exit, origin))

        # Sort options based on query type
        if query_type == "depart_at":
            # Earliest arrival first, then latest departure
            all_options.sort(key=lambda x: (x[1], -x[0]))
        else: # arrive_by
            # Latest departure first, then earliest arrival
            all_options.sort(key=lambda x: (-x[0], x[1]))

        # Helper to trace paths
        def build_journey(dep_time, arr_time, enter_c, exit_c) -> Journey:
            legs = []
            curr_enter = enter_c
            curr_exit = exit_c

            while curr_enter:
                # Build the leg
                trip = self.static_manager.trips.get(curr_enter.trip_id, {})
                route = self.static_manager.routes.get(trip.get("route_id", ""), {})

                leg = JourneyLeg(
                    trip_id=curr_enter.trip_id,
                    route_name=route.get("route_short_name", route.get("route_long_name", "Unknown")),
                    headsign=trip.get("trip_headsign", "Unknown"),
                    dep_stop=curr_enter.dep_stop,
                    arr_stop=curr_exit.arr_stop,
                    dep_time=curr_enter.dep_time,
                    arr_time=curr_exit.arr_time
                )
                legs.append(leg)

                if curr_exit.arr_stop in dest_stops:
                    break

                # Find the next leg transfer
                next_enter = None
                next_exit = None
                transfer_prof = profiles.get(curr_exit.arr_stop, [])
                best_arr = MAX_TIME
                for p_dep, p_arr, pe, px in transfer_prof:
                    if p_dep >= curr_exit.arr_time and p_arr < best_arr:
                        best_arr = p_arr
                        next_enter = pe
                        next_exit = px

                curr_enter = next_enter
                curr_exit = next_exit

            return Journey(legs=legs, dep_time=dep_time, arr_time=arr_time)

        # Build top Journeys
        seen_signatures = set()
        for dep, arr, enter_c, exit_c, _ in all_options:
            journey = build_journey(dep, arr, enter_c, exit_c)
            if not journey.legs:
                continue

            sig = tuple(leg.trip_id for leg in journey.legs)
            if sig not in seen_signatures:
                seen_signatures.add(sig)
                journeys.append(journey)

            if len(journeys) >= 3:
                break

        return journeys
