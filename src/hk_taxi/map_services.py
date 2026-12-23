"""Shared public map service endpoint settings and sanitized HTTP errors."""

# Official migration: https://ask.openrouteservice.org/t/deprecating-api-openrouteservice-org-in-favour-of-api-heigit-org/7912/
ORS_DIRECTIONS_URL = "https://api.heigit.org/openrouteservice/v2/directions/driving-car/geojson"


def http_error_message(status, service="map"):
    detail = {
        401: "authentication failed; check local API credentials",
        403: "access denied; check permissions or available quota",
        404: "service endpoint not found",
        410: "service endpoint retired; update the application",
        429: "service rate limit reached",
    }.get(status, "service unavailable" if status >= 500 else "request rejected")
    return f"{service} HTTP {status}; {detail}; no automatic retry."
