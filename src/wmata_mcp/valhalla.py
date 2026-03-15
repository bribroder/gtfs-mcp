from typing import Tuple, Optional, Dict
import httpx

class ValhallaClient:
    def __init__(self, server_url: str):
        self.server_url = server_url

    def get_transit_stations_for_route(self, origin_lat: float, origin_lon: float,
                                      dest_lat: float, dest_lon: float) -> Tuple[Optional[Dict], Optional[Dict]]:
        """
        Requests transit routing from Valhalla.
        Returns the (origin_transit_stop, dest_transit_stop) with lat/lon that can be resolved
        against the GTFS static manager.
        """
        url = f"{self.server_url}/route"
        payload = {
            "locations": [
                {"lat": origin_lat, "lon": origin_lon},
                {"lat": dest_lat, "lon": dest_lon}
            ],
            "costing": "transit"
        }

        try:
            with httpx.Client() as client:
                response = client.post(url, json=payload, timeout=10.0)
                response.raise_for_status()
                data = response.json()

                # Extract first and last transit stops
                legs = data.get("trip", {}).get("legs", [])
                if not legs:
                    return None, None

                first_transit_stop = None
                last_transit_stop = None

                for leg in legs:
                    for maneuver in leg.get("maneuvers", []):
                        if "transit_info" in maneuver:
                            ti = maneuver["transit_info"]
                            transit_stops = ti.get("transit_stops", [])
                            if transit_stops:
                                if not first_transit_stop:
                                    first_transit_stop = transit_stops[0]
                                last_transit_stop = transit_stops[-1]

                return first_transit_stop, last_transit_stop

        except Exception as e:
            print(f"Error querying Valhalla: {e}")
            return None, None
