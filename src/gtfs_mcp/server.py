import sys
import logging
import time
from typing import Optional, Tuple, Dict, Any, List
from fastmcp import FastMCP

from .config import load_config
from .static_data import GTFSStaticManager
from .realtime import GTFSRealtimeClient
from .valhalla import ValhallaClient
from .otp import OTPClient

# Setup logging
logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("gtfs-mcp")

# Initialize managers
config = load_config()
static_manager = GTFSStaticManager(
    config.gtfs_static_url, config.gtfs_api_key, config.gtfs_static_cache_path
)
realtime_client = GTFSRealtimeClient(
    config.gtfs_vp_url, config.gtfs_tu_url, config.gtfs_alerts_url, config.gtfs_api_key
)
routing_engines = config.routing_engines or []
valhalla_client = ValhallaClient(config.valhalla_server_url) if "valhalla" in routing_engines else None
otp_client = OTPClient(config.otp_server_url) if "otp" in routing_engines else None

# Try loading static data synchronously on startup.
# This can take a few seconds but ensures the server is ready when running.
try:
    static_manager.load()
except Exception as e:
    logger.error(f"Failed to load static GTFS data: {e}")

# Create the MCP server
mcp = FastMCP("gtfs-mcp")

def resolve_transit_stations(origin_lat: float, origin_lon: float, dest_lat: float, dest_lon: float) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Iterates through configured routing engines to find transit optimal stations."""
    if not config.routing_engines:
        return None, None

    for engine in config.routing_engines:
        if engine == "valhalla":
            first, last = valhalla_client.get_transit_stations_for_route(origin_lat, origin_lon, dest_lat, dest_lon)
            if first or last:
                return first, last
        elif engine == "otp":
            first, last = otp_client.get_transit_stations_for_route(origin_lat, origin_lon, dest_lat, dest_lon)
            if first or last:
                return first, last
        else:
            logger.warning(f"Unknown routing engine configured: {engine}")

    return None, None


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


def _resolve_stops(
    origin_station_name: Optional[str], origin_lat: Optional[float], origin_lon: Optional[float],
    dest_station_name: Optional[str], dest_lat: Optional[float], dest_lon: Optional[float]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Helper to resolve origin and destination stops from names or coordinates."""
    origin_stops: List[Dict[str, Any]] = []
    dest_stops: List[Dict[str, Any]] = []

    # Check if we should use transit routing
    use_routing_for_origin = origin_lat is not None and origin_lon is not None and not origin_station_name
    use_routing_for_dest = dest_lat is not None and dest_lon is not None and not dest_station_name

    if use_routing_for_origin or use_routing_for_dest:
        # Default search locations
        search_orig_lat: Optional[float] = origin_lat
        search_orig_lon: Optional[float] = origin_lon
        search_dest_lat: Optional[float] = dest_lat
        search_dest_lon: Optional[float] = dest_lon

        # If one part of the location is missing, resolve it from the station name for the router
        if not use_routing_for_origin and origin_station_name:
            if stations := static_manager.get_station_by_name(origin_station_name):
                search_orig_lat, search_orig_lon = stations[0]["stop_lat"], stations[0]["stop_lon"]
        if not use_routing_for_dest and dest_station_name:
            if stations := static_manager.get_station_by_name(dest_station_name):
                search_dest_lat, search_dest_lon = stations[0]["stop_lat"], stations[0]["stop_lon"]

        # Query router if we have both origin and destination coordinates
        if all(v is not None for v in [search_orig_lat, search_orig_lon, search_dest_lat, search_dest_lon]):
            first, last = resolve_transit_stations(search_orig_lat, search_orig_lon, search_dest_lat, search_dest_lon)
            if first and use_routing_for_origin:
                lat, lon = first.get("lat"), first.get("lon")
                if lat is not None and lon is not None:
                    if closest := static_manager.get_closest_station(float(lat), float(lon)):
                        origin_stops = [closest]
            if last and use_routing_for_dest:
                lat, lon = last.get("lat"), last.get("lon")
                if lat is not None and lon is not None:
                    if closest := static_manager.get_closest_station(float(lat), float(lon)):
                        dest_stops = [closest]

    # Fallback for origin if routing wasn't used or failed
    if not origin_stops:
        if origin_station_name:
            origin_stops = static_manager.get_station_by_name(origin_station_name)
        elif origin_lat is not None and origin_lon is not None:
            if closest := static_manager.get_closest_station(origin_lat, origin_lon):
                origin_stops = [closest]

    # Fallback for destination
    if not dest_stops:
        if dest_station_name:
            dest_stops = static_manager.get_station_by_name(dest_station_name)
        elif dest_lat is not None and dest_lon is not None:
            if closest := static_manager.get_closest_station(dest_lat, dest_lon):
                dest_stops = [closest]

    return origin_stops, dest_stops


def _filter_arrivals_by_destination(
    arrivals: List[Dict[str, Any]],
    origin_stop_ids: List[str],
    dest_stops: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Filter arrivals to only include trains heading towards the destination."""
    if not dest_stops:
        return arrivals

    dest_stop_ids_list = [s["stop_id"] for s in dest_stops]
    all_dest_stop_ids = set(static_manager.get_all_child_stops(dest_stop_ids_list))
    origin_stop_ids_set = set(origin_stop_ids)

    valid_arrivals = []
    for arr in arrivals:
        trip_id = arr["trip_id"]
        trip_stops = static_manager.trip_to_stop_sequences.get(trip_id)
        if not trip_stops:
            continue

        origin_idx, dest_idx = -1, -1
        for i, st in enumerate(trip_stops):
            stop = static_manager.stops.get(st["stop_id"])
            actual_stop_id = stop.get("parent_station") or st["stop_id"]

            if origin_idx == -1 and actual_stop_id in origin_stop_ids_set:
                origin_idx = i

            if dest_idx == -1 and actual_stop_id in all_dest_stop_ids:
                dest_idx = i

        if origin_idx != -1 and dest_idx != -1 and dest_idx > origin_idx:
            valid_arrivals.append(arr)

    return valid_arrivals

@mcp.tool()
def get_next_train(
    origin_station_name: Optional[str] = None, origin_lat: Optional[float] = None, origin_lon: Optional[float] = None,
    dest_station_name: Optional[str] = None, dest_lat: Optional[float] = None, dest_lon: Optional[float] = None,
) -> str:
    """
    Find out when the next train bound for a destination will arrive at the origin station.
    You can provide either station names OR gps coordinates (lat/lon) for origin and destination.
    """
    origin_stops, dest_stops = _resolve_stops(
        origin_station_name, origin_lat, origin_lon, dest_station_name, dest_lat, dest_lon
    )

    if not origin_stops:
        return "Could not resolve origin station. Please provide a valid station name or coordinates."

    origin_stop_ids = [s["stop_id"] for s in origin_stops]
    all_origin_stop_ids = static_manager.get_all_child_stops(origin_stop_ids)

    try:
        arrivals = realtime_client.get_next_train_arrivals(all_origin_stop_ids)
        if not arrivals:
            names = sorted({s['stop_name'] for s in origin_stops})
            return f"No upcoming arrivals found for origin station(s): {', '.join(names)}"

        now = int(time.time())

        arrivals = _filter_arrivals_by_destination(arrivals, all_origin_stop_ids, dest_stops)

        if not arrivals:
            origin_names = sorted({s['stop_name'] for s in origin_stops})
            dest_names = sorted({s['stop_name'] for s in dest_stops}) if dest_stops else []
            if dest_names:
                return f"No upcoming arrivals found for {', '.join(origin_names)} bound for {', '.join(dest_names)}"
            return f"No upcoming arrivals found for {', '.join(origin_names)}"

        origin_names = sorted({s['stop_name'] for s in origin_stops})
        result = [f"Upcoming trains at {', '.join(origin_names)}:"]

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
        route = static_manager.get_route_by_name(line_name)
        if route:
            target_route_id = route["route_id"]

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
