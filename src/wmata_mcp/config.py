import yaml
from pydantic_settings import BaseSettings
from pydantic import Field

class AppConfig(BaseSettings):
    gtfs_api_key: str = Field(default="")
    gtfs_api_url: str = Field(default="https://api.wmata.com/gtfs")

    wmata_static_url: str = Field(default="https://api.wmata.com/gtfs/rail-gtfs-static.zip")
    wmata_vp_url: str = Field(default="https://api.wmata.com/gtfs/rail-gtfsrt-vehiclepositions.pb")
    wmata_tu_url: str = Field(default="https://api.wmata.com/gtfs/rail-gtfsrt-tripupdates.pb")
    wmata_alerts_url: str = Field(default="https://api.wmata.com/gtfs/rail-gtfsrt-alerts.pb")

    valhalla_server_url: str = Field(default="http://localhost:8002")

def load_config(path: str = "config.yaml") -> AppConfig:
    try:
        with open(path, "r") as f:
            data = yaml.safe_load(f) or {}
            return AppConfig(**data)
    except FileNotFoundError:
        # Return default config if file is missing, relying on defaults
        return AppConfig()
