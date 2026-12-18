import requests
from config import settings


class Checkout:
    def locate(self):
        return requests.get(
            "https://api.geoapify.com", params={"apiKey": settings.MAPS_KEY}, timeout=5)
