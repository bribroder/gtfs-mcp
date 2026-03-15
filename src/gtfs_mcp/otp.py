from typing import Tuple, Optional, Dict, Any
import httpx

class OTPClient:
    def __init__(self, server_url: str):
        self.server_url = server_url.rstrip("/")

    def get_transit_stations_for_route(self, origin_lat: float, origin_lon: float,
                                      dest_lat: float, dest_lon: float) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """
        Requests transit routing from OpenTripPlanner.
        Returns the (origin_transit_stop, dest_transit_stop) with lat/lon that can be resolved
        against the GTFS static manager.
        """
        url = f"{self.server_url}/plan"
        params = {
            "fromPlace": f"{origin_lat},{origin_lon}",
            "toPlace": f"{dest_lat},{dest_lon}",
            "mode": "TRANSIT,WALK",
            "arriveBy": "false",
            "wheelchair": "false",
            "locale": "en"
        }

        try:
            with httpx.Client() as client:
                response = client.get(url, params=params, timeout=10.0)
                response.raise_for_status()
                data = response.json()

                plan = data.get("plan", {})
                itineraries = plan.get("itineraries", [])

                if not itineraries:
                    return None, None

                first_itinerary = itineraries[0]
                legs = first_itinerary.get("legs", [])

                first_transit_stop = None
                last_transit_stop = None

                for leg in legs:
                    # OTP uses modes like SUBWAY, BUS, TRAM, RAIL, etc. for transit.
                    # We skip walk/bicycle/car legs.
                    if leg.get("mode") in ["SUBWAY", "BUS", "TRAM", "RAIL", "FERRY", "CABLE_CAR", "GONDOLA", "FUNICULAR"]:
                        frm = leg.get("from", {})
                        to = leg.get("to", {})

                        if not first_transit_stop and frm:
                            first_transit_stop = {
                                "lat": frm.get("lat"),
                                "lon": frm.get("lon"),
                                "stop_id": frm.get("stopId")
                            }

                        if to:
                            last_transit_stop = {
                                "lat": to.get("lat"),
                                "lon": to.get("lon"),
                                "stop_id": to.get("stopId")
                            }

                return first_transit_stop, last_transit_stop

        except Exception as e:
            print(f"Error querying OpenTripPlanner: {e}")
            return None, None
