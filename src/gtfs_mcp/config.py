import yaml
from typing import List, Optional
from pydantic_settings import BaseSettings
from pydantic import Field, model_validator

class AppConfig(BaseSettings):
    gtfs_api_key: str = Field(default="")
    gtfs_api_url: str = Field(default="https://api.example.com/gtfs")

    gtfs_static_url: str = Field(default="https://api.example.com/gtfs/rail-gtfs-static.zip")
    gtfs_static_cache_path: str = Field(default="gtfs_static_cache.zip")
    gtfs_vp_url: str = Field(default="https://api.example.com/gtfs/rail-gtfsrt-vehiclepositions.pb")
    gtfs_tu_url: str = Field(default="https://api.example.com/gtfs/rail-gtfsrt-tripupdates.pb")
    gtfs_alerts_url: str = Field(default="https://api.example.com/gtfs/rail-gtfsrt-alerts.pb")

    routing_engines: Optional[List[str]] = Field(default=None)
    valhalla_server_url: Optional[str] = Field(default=None)
    otp_server_url: Optional[str] = Field(default=None)

    @model_validator(mode="after")
    def check_routing_engine_urls(self):
        if self.routing_engines:
            for engine in self.routing_engines:
                url_attr = f"{engine}_server_url"
                if not getattr(self, url_attr, None):
                    raise ValueError(f"{engine}_server_url must be defined if '{engine}' is in routing_engines")
        return self

def load_config(path: str = "config.yaml") -> AppConfig:
    try:
        with open(path, "r") as f:
            data = yaml.safe_load(f) or {}
            return AppConfig(**data)
    except FileNotFoundError:
        # Return default config if file is missing, relying on defaults
        return AppConfig()
