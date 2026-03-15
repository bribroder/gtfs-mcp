from src.wmata_mcp.config import load_config
from src.wmata_mcp.static_data import GTFSStaticManager

config = load_config()
manager = GTFSStaticManager(config.wmata_static_url, config.gtfs_api_key)
manager.load()
print(manager.get_station_by_name("Union Station"))
