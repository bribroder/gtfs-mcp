import sys
import logging
from typing import Optional
from mcp.server.fastmcp import FastMCP

from .config import load_config
from .static_data import GTFSStaticManager
from .realtime import GTFSRealtimeClient
from .valhalla import ValhallaClient

# Setup logging
logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("wmata-mcp")

# Initialize managers
config = load_config()
static_manager = GTFSStaticManager(config.wmata_static_url, config.gtfs_api_key)
realtime_client = GTFSRealtimeClient(
    config.wmata_vp_url, config.wmata_tu_url, config.wmata_alerts_url, config.gtfs_api_key
)
valhalla_client = ValhallaClient(config.valhalla_server_url)

# Try loading static data synchronously on startup.
# This can take a few seconds but ensures the server is ready when running.
try:
    static_manager.load()
except Exception as e:
    logger.error(f"Failed to load static GTFS data: {e}")

# Create the MCP server
mcp = FastMCP("wmata-mcp")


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

    # 1. Use Valhalla if both origin and dest coords are provided but no names are provided
    # We do this FIRST so we don't accidentally fall back to haversine distance before valhalla
    if not origin_station_name and not dest_station_name and \
       origin_lat is not None and origin_lon is not None and dest_lat is not None and dest_lon is not None:
        first, last = valhalla_client.get_transit_stations_for_route(origin_lat, origin_lon, dest_lat, dest_lon)
        if first:
            lat = first.get("lat")
            lon = first.get("lon")
            if lat is not None and lon is not None:
                closest = static_manager.get_closest_station(float(lat), float(lon))
                if closest:
                    origin_stops = [closest]
        if last:
            lat = last.get("lat")
            lon = last.get("lon")
            if lat is not None and lon is not None:
                closest = static_manager.get_closest_station(float(lat), float(lon))
                if closest:
                    dest_stops = [closest]
    else:
        # Fallback to names or local haversine distance
        if origin_station_name:
            origin_stops = static_manager.get_station_by_name(origin_station_name)
        elif origin_lat is not None and origin_lon is not None:
            closest = static_manager.get_closest_station(origin_lat, origin_lon)
            if closest:
                origin_stops = [closest]

        if dest_station_name:
            dest_stops = static_manager.get_station_by_name(dest_station_name)
        elif dest_lat is not None and dest_lon is not None:
            closest = static_manager.get_closest_station(dest_lat, dest_lon)
            if closest:
                dest_stops = [closest]

    if not origin_stops:
        return "Could not resolve origin station. Please provide a valid station name or coordinates."

    origin_stop_ids = [s["stop_id"] for s in origin_stops]

    try:
        # Fetch arrivals
        arrivals = realtime_client.get_next_train_arrivals(origin_stop_ids)
        if not arrivals:
            names = [s['stop_name'] for s in origin_stops]
            return f"No upcoming arrivals found for origin station(s): {names}"

        import time
        now = int(time.time())

        # Filter trains to only those heading towards the destination
        if dest_stops:
            dest_stop_ids = {s["stop_id"] for s in dest_stops}

            valid_arrivals = []
            for arr in arrivals:
                trip_id = arr["trip_id"]
                trip = static_manager.trips.get(trip_id)
                if not trip:
                    continue

                # We need to check if the destination stop is in this trip's stop times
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
                    if st["stop_id"] in origin_stop_ids:
                        origin_idx = i
                    # Also handle parent stations if applicable
                    stop = static_manager.stops.get(st["stop_id"])
                    actual_stop_id = st["stop_id"]
                    if stop and stop.get("parent_station"):
                        actual_stop_id = stop["parent_station"]

                    if actual_stop_id in dest_stop_ids or st["stop_id"] in dest_stop_ids:
                        dest_idx = i

                if origin_idx != -1 and dest_idx != -1 and dest_idx > origin_idx:
                    valid_arrivals.append(arr)

            arrivals = valid_arrivals

        if not arrivals:
            names = [s['stop_name'] for s in origin_stops]
            dest_names = [s['stop_name'] for s in dest_stops] if dest_stops else []
            return f"No upcoming arrivals found for origin station(s): {names} bound for destination: {dest_names}"

        names = [s['stop_name'] for s in origin_stops]
        result = [f"Upcoming trains at {names}:"]

        for arr in arrivals[:5]:  # show next 5
            arr_time = arr["arrival_time"]
            mins = max(0, int((arr_time - now) / 60))
            route = static_manager.routes.get(arr["route_id"], {}).get("route_short_name", arr["route_id"])
            delay = arr["delay"]
            delay_str = f" ({abs(delay)}s {'late' if delay > 0 else 'early'})" if delay != 0 else ""
            result.append(f"- Line: {route} | Arriving in: {mins} minutes{delay_str}")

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
    parser = argparse.ArgumentParser(description="WMATA MCP Server")
    parser.add_argument("--transport", choices=["stdio", "sse"], default="stdio", help="Transport mode")
    parser.add_argument("--host", default="0.0.0.0", help="Host for SSE transport")
    parser.add_argument("--port", type=int, default=8000, help="Port for SSE transport")

    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    elif args.transport == "sse":
        # mcp.run() defaults to uvicorn under the hood for sse
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport="sse")

if __name__ == "__main__":
    main()
