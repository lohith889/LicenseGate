import requests

def added_call(gate):
    gate.call("search", "geoapify", "v2/places")
    return requests.get("https://api.geoapify.com/v1/geocode/search")
