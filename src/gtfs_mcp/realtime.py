from google.transit import gtfs_realtime_pb2
import httpx
from typing import List, Dict, Optional, Any

class GTFSRealtimeClient:
    def __init__(self, vp_url: str, tu_url: str, alerts_url: str, api_key: str):
        self.vp_url = vp_url
        self.tu_url = tu_url
        self.alerts_url = alerts_url
        self.api_key = api_key

    def _fetch_feed(self, url: str) -> Any:
        headers = {}
        if self.api_key:
            headers["api_key"] = self.api_key

        with httpx.Client() as client:
            response = client.get(url, headers=headers, follow_redirects=True, timeout=10.0)
            response.raise_for_status()

        feed = gtfs_realtime_pb2.FeedMessage() # type: ignore
        feed.ParseFromString(response.content)
        return feed

    def get_trip_updates(self) -> List[Any]:
        feed = self._fetch_feed(self.tu_url)
        updates = []
        for entity in feed.entity:
            if entity.HasField('trip_update'):
                updates.append(entity.trip_update)
        return updates

    def get_alerts(self) -> List[Any]:
        feed = self._fetch_feed(self.alerts_url)
        alerts = []
        for entity in feed.entity:
            if entity.HasField('alert'):
                alerts.append(entity.alert)
        return alerts

    def get_next_train_arrivals(self, stop_ids: List[str]) -> List[Dict[str, Any]]:
        """
        Returns upcoming arrivals for a list of stop_ids
        """
        updates = self.get_trip_updates()
        arrivals = []

        for update in updates:
            for stop_time_update in update.stop_time_update:
                if stop_time_update.stop_id in stop_ids:
                    if stop_time_update.HasField('arrival') and stop_time_update.arrival.time > 0:
                        arrivals.append({
                            "trip_id": update.trip.trip_id,
                            "route_id": update.trip.route_id,
                            "stop_id": stop_time_update.stop_id,
                            "arrival_time": stop_time_update.arrival.time,
                            "delay": stop_time_update.arrival.delay if stop_time_update.arrival.HasField('delay') else 0
                        })

        # Sort by closest arrival time
        arrivals.sort(key=lambda x: x["arrival_time"])
        return arrivals

    def check_alerts_for_entity(self, route_id: Optional[str] = None, stop_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        alerts = self.get_alerts()
        relevant_alerts = []

        for alert in alerts:
            is_relevant = False
            for ie in alert.informed_entity:
                if route_id and ie.route_id == route_id:
                    is_relevant = True
                    break
                if stop_ids and ie.stop_id in stop_ids:
                    is_relevant = True
                    break

            if is_relevant:
                relevant_alerts.append({
                    "id": getattr(alert, 'id', 'unknown'),
                    "cause": gtfs_realtime_pb2.Alert.Cause.Name(alert.cause) if alert.HasField('cause') else 'UNKNOWN_CAUSE', # type: ignore
                    "effect": gtfs_realtime_pb2.Alert.Effect.Name(alert.effect) if alert.HasField('effect') else 'UNKNOWN_EFFECT', # type: ignore
                    "header_text": alert.header_text.translation[0].text if alert.HasField('header_text') and alert.header_text.translation else "No header",
                    "description_text": alert.description_text.translation[0].text if alert.HasField('description_text') and alert.description_text.translation else "No description"
                })

        return relevant_alerts
