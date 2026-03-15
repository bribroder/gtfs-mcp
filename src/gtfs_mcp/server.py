import sys
import logging
from typing import Optional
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

            # Use CSA to find the optimal path
            if csa_router:
                start_time = csa_router.get_current_seconds()
                path = csa_router.plan_route(set(origin_stop_ids), dest_stop_ids, start_time)
                if path and len(path) > 0:
                    # Look at the first leg of the journey
                    first_leg_trip_id = path[0].trip_id
                    first_leg_trip = static_manager.trips.get(first_leg_trip_id)
                    if first_leg_trip:
                        valid_route_ids.add(first_leg_trip["route_id"])
                        valid_direction_ids.add(first_leg_trip["direction_id"])

            valid_arrivals = []
            for arr in arrivals:
                trip_id = arr["trip_id"]
                trip = static_manager.trips.get(trip_id)
                if not trip:
                    continue

                # Fast path: If CSA found a route, filter by the matching route and direction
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

        import datetime

        def _get_minutes_until(arr_time_val) -> int:
            """Handles string 'HH:MM:SS', seconds since midnight, and unix timestamps."""
            if isinstance(arr_time_val, str):
                parts = arr_time_val.split(':')
                if len(parts) == 3:
                    h, m, s = map(int, parts)
                    arr_sec = h * 3600 + m * 60 + s
                    curr_time = datetime.datetime.now()
                    now_sec = curr_time.hour * 3600 + curr_time.minute * 60 + curr_time.second

                    # Handle trips wrapping past midnight
                    if arr_sec < now_sec and now_sec > 20 * 3600 and arr_sec < 4 * 3600:
                        arr_sec += 24 * 3600
                    return int((arr_sec - now_sec) / 60)

            # If it's an integer representing Unix epoch
            if isinstance(arr_time_val, (int, float)) and arr_time_val > 1000000000:
                return int((arr_time_val - time.time()) / 60)

            # If it's an integer representing seconds since midnight
            if isinstance(arr_time_val, (int, float)):
                curr_time = datetime.datetime.now()
                now_sec = curr_time.hour * 3600 + curr_time.minute * 60 + curr_time.second

                # Handle trips wrapping past midnight
                if arr_time_val < now_sec and now_sec > 20 * 3600 and arr_time_val < 4 * 3600:
                    arr_time_val += 24 * 3600
                return int((arr_time_val - now_sec) / 60)

            return 0

        # Pre-calculate minutes and filter out trains that have already passed by more than 1 minute
        processed_arrivals = []
        for arr in arrivals:
            mins = _get_minutes_until(arr["arrival_time"])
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
            delay = arr["delay"]
            delay_str = f" ({abs(delay)}s {'late' if delay > 0 else 'early'})" if delay != 0 else ""
            result.append(f"- Line: {route} | Arriving in: {display_mins} minutes{delay_str}")

        return "\n".join(result)

    except Exception as e:
        logger.error(f"Error fetching realtime data: {e}", exc_info=True)
        return f"Error fetching realtime data: {str(e)}"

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
