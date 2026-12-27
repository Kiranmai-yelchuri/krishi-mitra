import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.schemas.phase2 import (
    CurrentWeatherConditions,
    CurrentWeatherUnits,
    DailyForecastItem,
    DailyForecastUnits,
    WeatherLocation,
    WeatherResponse,
)

logger = logging.getLogger("uvicorn.error")

OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
CURRENT_VARIABLES = (
    "temperature_2m,relative_humidity_2m,precipitation,rain,wind_speed_10m"
)
DAILY_VARIABLES = (
    "temperature_2m_max,temperature_2m_min,precipitation_sum,"
    "precipitation_probability_max,wind_speed_10m_max"
)
DEFAULT_TIMEOUT_SECONDS = 10.0
WEATHER_CACHE_TTL_SECONDS = 25 * 60  # 25 minutes

# In-memory cache: key -> (monotonic_timestamp, WeatherResponse)
_weather_cache: dict[str, tuple[float, WeatherResponse]] = {}


def _build_cache_key(
    lat: Optional[float],
    lon: Optional[float],
    location: Optional[str],
    language: str,
) -> str:
    if location is not None:
        normalized_loc = " ".join(location.strip().lower().split())
        return f"loc:{normalized_loc}|lang:{language}"
    assert lat is not None and lon is not None
    return f"coords:{round(lat, 3)},{round(lon, 3)}|lang:{language}"


def _build_rate_limit_fallback(
    *,
    lat: Optional[float],
    lon: Optional[float],
    location: Optional[str],
    language: str,
) -> WeatherResponse:
    """Return a clean fallback WeatherResponse when Open-Meteo returns HTTP 429 and no cache exists."""
    is_te = language == "te"
    note = (
        "వాతావరణ సేవ తాత్కాలికంగా పరిమితిలో ఉంది (HTTP 429). దయచేసి కొన్ని నిమిషాల తర్వాత మళ్లీ ప్రయత్నించండి."
        if is_te
        else "Weather data is temporarily rate-limited (HTTP 429). Please retry in a few minutes."
    )
    return WeatherResponse(
        source="open-meteo-fallback",
        location=WeatherLocation(
            name=location or "Selected Location",
            latitude=lat if lat is not None else 0.0,
            longitude=lon if lon is not None else 0.0,
        ),
        current_units=CurrentWeatherUnits(
            time="iso8601",
            temperature_2m="°C",
            relative_humidity_2m="%",
            precipitation="mm",
            rain="mm",
            wind_speed_10m="km/h",
        ),
        current=CurrentWeatherConditions(
            time=datetime.now(timezone.utc).isoformat(),
            temperature_2m=0.0,
            relative_humidity_2m=0.0,
            precipitation=0.0,
            rain=0.0,
            wind_speed_10m=0.0,
        ),
        forecast_units=DailyForecastUnits(
            time="iso8601",
            temperature_2m_max="°C",
            temperature_2m_min="°C",
            precipitation_sum="mm",
            precipitation_probability_max="%",
            wind_speed_10m_max="km/h",
        ),
        forecast=[],
        advisory_notes=[note],
    )


class WeatherValidationError(Exception):
    """Raised when weather query parameters are missing, incomplete, conflicting, or out of range."""


class LocationNotFoundError(Exception):
    """Raised when Open-Meteo Geocoding finds no matching location."""


class WeatherTimeoutError(Exception):
    """Raised when an Open-Meteo request times out."""


class WeatherUpstreamError(Exception):
    """Raised when Open-Meteo returns an error status or unexpected payload."""


class WeatherRateLimitError(WeatherUpstreamError):
    """Raised when Open-Meteo returns HTTP 429 Too Many Requests."""


def validate_weather_query(
    lat: Optional[float],
    lon: Optional[float],
    location: Optional[str],
) -> tuple[Optional[float], Optional[float], Optional[str]]:
    """Validate that the caller supplies either (lat, lon) OR location name, never both."""
    cleaned_location = location.strip() if location is not None else None
    has_location = cleaned_location is not None and cleaned_location != ""
    has_lat = lat is not None
    has_lon = lon is not None

    if location is not None and not has_location:
        raise WeatherValidationError("Location name cannot be empty.")

    if has_location and (has_lat or has_lon):
        raise WeatherValidationError(
            "Provide either coordinates ('lat' and 'lon') or 'location', not both."
        )

    if not has_location and not (has_lat or has_lon):
        raise WeatherValidationError(
            "Provide either both 'lat' and 'lon' coordinates or a 'location' name."
        )

    if not has_location and (has_lat != has_lon):
        raise WeatherValidationError("Both 'lat' and 'lon' must be provided together.")

    if has_lat and has_lon:
        assert lat is not None and lon is not None
        if lat < -90.0 or lat > 90.0:
            raise WeatherValidationError("Latitude ('lat') must be between -90 and 90.")
        if lon < -180.0 or lon > 180.0:
            raise WeatherValidationError("Longitude ('lon') must be between -180 and 180.")
        return lat, lon, None

    return None, None, cleaned_location


def _build_advisory_notes(
    current: CurrentWeatherConditions,
    forecast: list[DailyForecastItem],
    language: str,
) -> list[str]:
    """Generate transparent, threshold-based agricultural reminders separate from raw measurements."""
    is_te = language == "te"
    notes: list[str] = []

    if current.precipitation > 0 or current.rain > 0:
        notes.append(
            "ప్రస్తుతం వర్షం పడుతున్నందున మందుల పిచికారీని వాయిదా వేయండి మరియు నీటి పారుదల సరిగ్గా ఉందో చూడండి."
            if is_te
            else "Current precipitation detected: avoid spraying chemicals now and check field drainage."
        )
    if current.relative_humidity_2m >= 80:
        notes.append(
            "గాలిలో తేమ ఎక్కువగా ఉంది; ఆకు మచ్చలు మరియు శిలీంధ్ర తెగుళ్ల కోసం పంటను నిశితంగా గమనించండి."
            if is_te
            else "High current relative humidity (>=80%): monitor leaves closely for fungal disease symptoms."
        )
    if current.wind_speed_10m >= 20:
        notes.append(
            "గాలి వేగం ఎక్కువగా ఉంది; మందులు గాలికి కొట్టుకుపోకుండా పిచికారీని వాయిదా వేయండి."
            if is_te
            else "Strong current wind (>=20 km/h): delay foliar spraying to reduce drift."
        )
    if current.temperature_2m >= 35:
        notes.append(
            "ఉష్ణోగ్రత ఎక్కువగా ఉంది; తేమ ఆవిరి తక్కువగా ఉండేలా ఉదయం లేదా సాయంత్రం నీరు పెట్టండి."
            if is_te
            else "High current temperature (>=35 °C): consider irrigating in early morning or late evening."
        )

    upcoming_rain = any(
        (day.precipitation_sum is not None and day.precipitation_sum >= 5.0)
        for day in forecast[:2]
    )
    if upcoming_rain:
        notes.append(
            "రాబోయే 48 గంటల్లో వర్ష సూచన ఉంది; ఎరువులు లేదా మందుల పిచికారీని తగిన విధంగా ప్లాన్ చేసుకోండి."
            if is_te
            else "Forecast indicates notable rainfall in the next 48 hours: plan field operations and spraying accordingly."
        )

    return notes


async def _fetch_json(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    try:
        response = await client.get(url, params=params)
        response.raise_for_status()
        payload = response.json()
    except httpx.TimeoutException as exc:
        logger.warning("Open-Meteo request timed out for %s", url)
        raise WeatherTimeoutError("Weather service timed out. Please try again.") from exc
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "Open-Meteo returned HTTP %s for %s",
            exc.response.status_code,
            url,
        )
        if exc.response.status_code == 429:
            raise WeatherRateLimitError(
                "Weather service is temporarily rate-limited."
            ) from exc
        raise WeatherUpstreamError(
            "Weather service returned an error. Please try again later."
        ) from exc
    except (httpx.RequestError, ValueError) as exc:
        logger.warning("Open-Meteo request failed for %s (%s): %s", url, type(exc).__name__, exc)
        raise WeatherUpstreamError(
            "Unable to reach the weather service. Please try again later."
        ) from exc

    if not isinstance(payload, dict):
        raise WeatherUpstreamError("Unexpected response format from weather service.")
    return payload


async def _geocode_location(client: httpx.AsyncClient, location_name: str) -> WeatherLocation:
    data = await _fetch_json(
        client,
        OPEN_METEO_GEOCODING_URL,
        {"name": location_name, "count": 1, "language": "en", "format": "json"},
    )
    results = data.get("results")
    if not isinstance(results, list) or not results:
        raise LocationNotFoundError(f"Location '{location_name}' was not found.")

    first = results[0]
    try:
        return WeatherLocation(
            name=first.get("name") or location_name,
            latitude=float(first["latitude"]),
            longitude=float(first["longitude"]),
            country=first.get("country"),
            admin1=first.get("admin1"),
            timezone=first.get("timezone"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise WeatherUpstreamError("Invalid geocoding payload from weather service.") from exc


def _parse_daily_forecast(daily_block: dict[str, Any]) -> list[DailyForecastItem]:
    times = daily_block.get("time") or []
    if not isinstance(times, list):
        return []

    def _at(key: str, idx: int) -> Optional[float]:
        values = daily_block.get(key)
        if not isinstance(values, list) or idx >= len(values) or values[idx] is None:
            return None
        try:
            return float(values[idx])
        except (TypeError, ValueError):
            return None

    items: list[DailyForecastItem] = []
    for idx, date_value in enumerate(times):
        items.append(
            DailyForecastItem(
                date=str(date_value),
                temperature_2m_max=_at("temperature_2m_max", idx),
                temperature_2m_min=_at("temperature_2m_min", idx),
                precipitation_sum=_at("precipitation_sum", idx),
                precipitation_probability_max=_at("precipitation_probability_max", idx),
                wind_speed_10m_max=_at("wind_speed_10m_max", idx),
            )
        )
    return items


async def get_weather_advisory(
    *,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    location: Optional[str] = None,
    language: str = "en",
    forecast_days: int = 5,
    client: Optional[httpx.AsyncClient] = None,
) -> WeatherResponse:
    """Fetch current weather and daily forecast from Open-Meteo and attach rule-based notes."""
    validated_lat, validated_lon, validated_location = validate_weather_query(lat, lon, location)
    lang = "te" if language.strip().lower() == "te" else "en"
    cache_key = _build_cache_key(validated_lat, validated_lon, validated_location, lang)
    cached_entry = _weather_cache.get(cache_key)
    now = time.monotonic()

    if cached_entry is not None and (now - cached_entry[0]) < WEATHER_CACHE_TTL_SECONDS:
        logger.info("Serving cached weather response for key '%s'.", cache_key)
        return cached_entry[1]

    async def _execute(http_client: httpx.AsyncClient) -> WeatherResponse:
        if validated_location is not None:
            resolved_location = await _geocode_location(http_client, validated_location)
        else:
            assert validated_lat is not None and validated_lon is not None
            resolved_location = WeatherLocation(
                name=None,
                latitude=validated_lat,
                longitude=validated_lon,
            )

        forecast_data = await _fetch_json(
            http_client,
            OPEN_METEO_FORECAST_URL,
            {
                "latitude": resolved_location.latitude,
                "longitude": resolved_location.longitude,
                "current": CURRENT_VARIABLES,
                "daily": DAILY_VARIABLES,
                "timezone": "auto",
                "forecast_days": forecast_days,
            },
        )

        raw_current = forecast_data.get("current")
        raw_current_units = forecast_data.get("current_units")
        raw_daily = forecast_data.get("daily")
        raw_daily_units = forecast_data.get("daily_units")

        if (
            not isinstance(raw_current, dict)
            or not isinstance(raw_current_units, dict)
            or not isinstance(raw_daily, dict)
            or not isinstance(raw_daily_units, dict)
        ):
            raise WeatherUpstreamError("Incomplete weather data returned by Open-Meteo.")

        try:
            current = CurrentWeatherConditions(
                time=str(raw_current["time"]),
                temperature_2m=float(raw_current["temperature_2m"]),
                relative_humidity_2m=float(raw_current["relative_humidity_2m"]),
                precipitation=float(raw_current["precipitation"]),
                rain=float(raw_current["rain"]),
                wind_speed_10m=float(raw_current["wind_speed_10m"]),
            )
            current_units = CurrentWeatherUnits(
                time=str(raw_current_units.get("time", "iso8601")),
                temperature_2m=str(raw_current_units["temperature_2m"]),
                relative_humidity_2m=str(raw_current_units["relative_humidity_2m"]),
                precipitation=str(raw_current_units["precipitation"]),
                rain=str(raw_current_units["rain"]),
                wind_speed_10m=str(raw_current_units["wind_speed_10m"]),
            )
            forecast_units = DailyForecastUnits(
                time=str(raw_daily_units.get("time", "iso8601")),
                temperature_2m_max=str(raw_daily_units["temperature_2m_max"]),
                temperature_2m_min=str(raw_daily_units["temperature_2m_min"]),
                precipitation_sum=str(raw_daily_units["precipitation_sum"]),
                precipitation_probability_max=(
                    str(raw_daily_units["precipitation_probability_max"])
                    if "precipitation_probability_max" in raw_daily_units
                    else None
                ),
                wind_speed_10m_max=(
                    str(raw_daily_units["wind_speed_10m_max"])
                    if "wind_speed_10m_max" in raw_daily_units
                    else None
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise WeatherUpstreamError("Malformed weather values returned by Open-Meteo.") from exc

        forecast_items = _parse_daily_forecast(raw_daily)
        resolved_location = resolved_location.model_copy(
            update={
                "latitude": float(forecast_data.get("latitude", resolved_location.latitude)),
                "longitude": float(forecast_data.get("longitude", resolved_location.longitude)),
                "timezone": forecast_data.get("timezone", resolved_location.timezone),
                "timezone_abbreviation": forecast_data.get("timezone_abbreviation"),
            }
        )

        return WeatherResponse(
            source="open-meteo",
            location=resolved_location,
            current_units=current_units,
            current=current,
            forecast_units=forecast_units,
            forecast=forecast_items,
            advisory_notes=_build_advisory_notes(current, forecast_items, lang),
        )

    try:
        if client is not None:
            result = await _execute(client)
        else:
            async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS) as owned_client:
                result = await _execute(owned_client)
    except WeatherRateLimitError:
        if cached_entry is not None:
            logger.warning(
                "Open-Meteo returned HTTP 429; returning stale cached weather for key '%s'.",
                cache_key,
            )
            return cached_entry[1]
        logger.warning(
            "Open-Meteo returned HTTP 429 with no cached reading for key '%s'; returning fallback.",
            cache_key,
        )
        return _build_rate_limit_fallback(
            lat=validated_lat,
            lon=validated_lon,
            location=validated_location,
            language=lang,
        )

    _weather_cache[cache_key] = (time.monotonic(), result)
    return result
