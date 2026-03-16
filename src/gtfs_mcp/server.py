import datetime
import sys
import logging
from typing import Optional
import dateparser
from fastmcp import FastMCP

from .config import load_config
from .static_data import GTFSStaticManager
from .realtime import GTFSRealtimeClient
from .csa import CSA

# Setup logging
logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("gtfs-mcp")

# Initialize managers
config = load_config()
static_manager = GTFSStaticManager(config.gtfs_static_url, config.gtfs_api_key)
realtime_client = GTFSRealtimeClient(
    config.gtfs_vp_url, config.gtfs_tu_url, config.gtfs_alerts_url, config.gtfs_api_key
)

# Try loading static data synchronously on startup.
# This can take a few seconds but ensures the server is ready when running.
try:
    static_manager.load()
    csa_router = CSA(static_manager)
except Exception as e:
    logger.error(f"Failed to load static GTFS data: {e}")
    csa_router = None

# Create the MCP server
mcp = FastMCP("gtfs-mcp")

@mcp.tool()
def list_stations_by_line(line_name: str) -> str:
    """
    List all station names for a given rail line (e.g. 'Red', 'Blue', 'Silver', 'Green', 'Yellow', 'Orange').
    """
    stations = static_manager.get_stations_by_route(line_name)
    if not stations:
        return f"No stations found for line: {line_name}. Please check the line name."

    station_names = sorted(list({s["stop_name"] for s in stations}))
    return f"Stations on the {line_name} line:\n" + "\n".join(f"- {name}" for name in station_names)

@mcp.tool()
def get_next_train(
    origin_station_name: Optional[str] = None,
    origin_lat: Optional[float] = None,
    origin_lon: Optional[float] = None,
    dest_station_name: Optional[str] = None,
    dest_lat: Optional[float] = None,
    dest_lon: Optional[float] = None,
) -> str:
    """
    Find out when the next train bound for a destination will arrive at the origin station.
    You can provide either station names OR gps coordinates (lat/lon) for origin and destination.
    """
    origin_stops = []
    dest_stops = []

    # Resolve origin
    if origin_station_name:
        origin_stops = static_manager.get_station_by_name(origin_station_name)
    elif origin_lat is not None and origin_lon is not None:
        closest = static_manager.get_closest_station(origin_lat, origin_lon)
        if closest:
            origin_stops = [closest]

    # Resolve destination
    if dest_station_name:
        dest_stops = static_manager.get_station_by_name(dest_station_name)
    elif dest_lat is not None and dest_lon is not None:
        closest = static_manager.get_closest_station(dest_lat, dest_lon)
        if closest:
            dest_stops = [closest]

    if not origin_stops:
        return "Could not resolve origin station. Please provide a valid station name or coordinates."

    origin_stop_ids = [s["stop_id"] for s in origin_stops]
    origin_stop_ids = static_manager.get_all_child_stops(origin_stop_ids)

    try:
        # Fetch arrivals
        arrivals = realtime_client.get_next_train_arrivals(origin_stop_ids)
        if not arrivals:
            names = [s['stop_name'] for s in origin_stops]
            return f"No upcoming arrivals found for origin station(s): {names}"

        import time

        # Filter trains to only those heading towards the destination
        if dest_stops:
            dest_stop_ids = [s["stop_id"] for s in dest_stops]
            dest_stop_ids = set(static_manager.get_all_child_stops(dest_stop_ids))

            valid_route_ids = set()
            valid_direction_ids = set()

            # Use pCSA to find the Pareto-optimal paths
            if csa_router:
                start_time = csa_router.get_current_seconds()
                active_services = static_manager.get_active_services(datetime.date.today())
                optimal_connections = csa_router.plan_route_profile(
                    set(origin_stop_ids), dest_stop_ids, start_time, active_services=active_services
                )

                for conn in optimal_connections:
                    first_leg_trip = static_manager.trips.get(conn.trip_id)
                    if first_leg_trip:
                        valid_route_ids.add(first_leg_trip["route_id"])
                        valid_direction_ids.add(first_leg_trip["direction_id"])

            valid_arrivals = []
            for arr in arrivals:
                trip_id = arr["trip_id"]
                trip = static_manager.trips.get(trip_id)
                if not trip:
                    continue

                # Fast path: If pCSA found routes, filter by the matching routes and directions
                if valid_route_ids and valid_direction_ids:
                    if trip["route_id"] in valid_route_ids and trip["direction_id"] in valid_direction_ids:
                        valid_arrivals.append(arr)
                    continue

                # Fallback: We need to check if the destination stop is in this trip's stop times
                # And it must be AFTER the origin stop
                trip_stops = []
                for st in static_manager.stop_times:
                    if st["trip_id"] == trip_id:
                        trip_stops.append(st)

                # Sort by stop_sequence
                trip_stops.sort(key=lambda x: int(x["stop_sequence"]))

                # Check if dest is after origin
                origin_idx = -1
                dest_idx = -1
                for i, st in enumerate(trip_stops):
                    # Also handle parent stations if applicable
                    stop = static_manager.stops.get(st["stop_id"])
                    actual_stop_id = st["stop_id"]
                    if stop and stop.get("parent_station"):
                        actual_stop_id = stop["parent_station"]

                    if actual_stop_id in origin_stop_ids or st["stop_id"] in origin_stop_ids:
                        origin_idx = i

                    if actual_stop_id in dest_stop_ids or st["stop_id"] in dest_stop_ids:
                        dest_idx = i

                if origin_idx != -1 and dest_idx != -1 and dest_idx > origin_idx:
                    valid_arrivals.append(arr)

            arrivals = valid_arrivals

        now = int(time.time())

        # Pre-calculate minutes and filter out trains that have already passed by more than 1 minute
        processed_arrivals = []
        for arr in arrivals:
            arr_time = arr["arrival_time"]
            mins = int((arr_time - now) / 60)
            if mins >= -1:
                processed_arrivals.append((arr, mins))

        # Sort by minutes
        processed_arrivals.sort(key=lambda x: x[1])

        if not processed_arrivals:
            names = [s['stop_name'] for s in origin_stops]
            dest_names = [s['stop_name'] for s in dest_stops] if dest_stops else []
            return f"No upcoming arrivals found for origin station(s): {names} bound for destination: {dest_names}"

        names = [s['stop_name'] for s in origin_stops]
        result = [f"Upcoming trains at {names}:"]

        for arr, mins in processed_arrivals[:5]:  # show next 5
            display_mins = max(0, mins)
            route = static_manager.routes.get(arr["route_id"], {}).get("route_short_name", arr["route_id"])

            trip = static_manager.trips.get(arr["trip_id"], {})
            headsign = trip.get("trip_headsign", "Unknown Destination")

            delay = arr["delay"]
            delay_str = f" ({abs(delay)}s {'late' if delay > 0 else 'early'})" if delay != 0 else ""
            result.append(f"- Line: {route} (bound for {headsign}) | Arriving in: {display_mins} minutes{delay_str}")

        return "\n".join(result)

    except Exception as e:
        logger.error(f"Error fetching realtime data: {e}", exc_info=True)
        return f"Error fetching realtime data: {str(e)}"

@mcp.tool()
def plan_trip(
    origin_station_name: str,
    dest_station_name: str,
    date_time_str: str,
    query_type: str = "depart_at"
) -> str:
    """
    Plan a transit trip in the future using the scheduled GTFS timetable.
    - origin_station_name: e.g. "Metro Center"
    - dest_station_name: e.g. "Shady Grove"
    - date_time_str: Human-readable date and time (e.g. "tomorrow at 8am", "2024-05-15 10:00")
    - query_type: 'depart_at' (leave after this time) or 'arrive_by' (reach destination before this time)
    """
    if query_type not in ["depart_at", "arrive_by"]:
        return "Invalid query_type. Must be 'depart_at' or 'arrive_by'."

    if not csa_router:
        return "Routing engine is not available."

    origin_stops = static_manager.get_station_by_name(origin_station_name)
    if not origin_stops:
        return f"Could not find origin station matching '{origin_station_name}'."

    dest_stops = static_manager.get_station_by_name(dest_station_name)
    if not dest_stops:
        return f"Could not find destination station matching '{dest_station_name}'."

    # Parse date
    dt = dateparser.parse(date_time_str)
    if not dt:
        return f"Could not understand the date/time '{date_time_str}'."

    # GTFS uses seconds from midnight. If dt is past midnight (e.g., 1 AM),
    # it might be considered part of the *previous* day's service schedule.
    # For simplicity, we get the active services for the target day.
    target_date = dt.date()
    target_seconds = dt.hour * 3600 + dt.minute * 60 + dt.second

    # Standard GTFS often extends to 25:00:00 (1am the next day) for night trips.
    # So if time is very early morning, also consider it might be yesterday's schedule
    active_services = static_manager.get_active_services(target_date)
    if dt.hour < 3:
        yesterday = target_date - datetime.timedelta(days=1)
        active_services.update(static_manager.get_active_services(yesterday))
        # Add 24h to target seconds if we are routing using yesterday's schedule
        target_seconds += 24 * 3600

    origin_stop_ids = set(static_manager.get_all_child_stops([s["stop_id"] for s in origin_stops]))
    dest_stop_ids = set(static_manager.get_all_child_stops([s["stop_id"] for s in dest_stops]))

    try:
        journeys = csa_router.plan_trip(
            origin_stops=origin_stop_ids,
            dest_stops=dest_stop_ids,
            target_time=target_seconds,
            active_services=active_services,
            query_type=query_type,
            max_window_seconds=7200
        )

        if not journeys:
            return "No valid itineraries found for that date/time between those stations."

        def format_time(seconds: int) -> str:
            h = (seconds // 3600) % 24
            m = (seconds % 3600) // 60
            ampm = "AM" if h < 12 else "PM"
            h_12 = h % 12
            if h_12 == 0:
                h_12 = 12
            return f"{h_12}:{m:02d} {ampm}"

        result = [f"Top 3 itineraries for '{date_time_str}' ({query_type}):"]

        for idx, journey in enumerate(journeys, 1):
            result.append(f"\n--- Itinerary {idx} ---")
            result.append(f"Departs: {format_time(journey.dep_time)} | Arrives: {format_time(journey.arr_time)}")

            for leg in journey.legs:
                dep_name = static_manager.stops.get(leg.dep_stop, {}).get("stop_name", leg.dep_stop)
                arr_name = static_manager.stops.get(leg.arr_stop, {}).get("stop_name", leg.arr_stop)

                result.append(
                    f"  Ride {leg.route_name} Line towards {leg.headsign}:\n"
                    f"    Board at {dep_name} ({format_time(leg.dep_time)})\n"
                    f"    Alight at {arr_name} ({format_time(leg.arr_time)})"
                )

        return "\n".join(result)

    except Exception as e:
        logger.error(f"Error planning trip: {e}", exc_info=True)
        return f"Error planning trip: {str(e)}"

@mcp.tool()
def check_service_alerts(line_name: Optional[str] = None, station_name: Optional[str] = None) -> str:
    """
    Check if a service alert could affect the journey.
    You can specify a rail line name (e.g. 'Red') or a station name.
    """
    target_route_id = None
    stop_ids = []

    if line_name:
        for route in static_manager.routes.values():
            if route["route_short_name"].lower() == line_name.lower() or \
               line_name.lower() in route["route_long_name"].lower():
                target_route_id = route["route_id"]
                break

    if station_name:
        stations = static_manager.get_station_by_name(station_name)
        stop_ids = [s["stop_id"] for s in stations]
        stop_ids = static_manager.get_all_child_stops(stop_ids)

    if not target_route_id and not stop_ids:
        return "Please provide a valid line name or station name to check alerts for."

    try:
        alerts = realtime_client.check_alerts_for_entity(route_id=target_route_id, stop_ids=stop_ids)
        if not alerts:
            return "No service alerts found for the specified line/station."

        result = ["Service Alerts:"]
        for alert in alerts:
            result.append(f"- [{alert['cause']} -> {alert['effect']}] {alert['header_text']}")
            result.append(f"  {alert['description_text']}\n")

        return "\n".join(result)

    except Exception as e:
        logger.error(f"Error fetching alerts: {e}", exc_info=True)
        return f"Error fetching alerts: {str(e)}"

def main():
    import argparse
    parser = argparse.ArgumentParser(description="GTFS MCP Server")
    parser.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio", help="Transport mode")
    parser.add_argument("--host", default="0.0.0.0", help="Host for HTTP/SSE transport")
    parser.add_argument("--port", type=int, default=8000, help="Port for HTTP/SSE transport")

    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    elif args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)
    elif args.transport == "streamable-http":
        mcp.run(transport="streamable-http", host=args.host, port=args.port)

if __name__ == "__main__":
    main()
