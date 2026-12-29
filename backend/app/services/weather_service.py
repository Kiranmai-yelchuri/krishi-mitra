import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi.concurrency import run_in_threadpool

from app.schemas.phase2 import (
    CurrentWeatherConditions,
    CurrentWeatherUnits,
    DailyForecastItem,
    DailyForecastUnits,
    WeatherCropAlert,
    WeatherLocation,
    WeatherResponse,
)

logger = logging.getLogger("uvicorn.error")

WEATHERAPI_FORECAST_URL = "https://api.weatherapi.com/v1/forecast.json"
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
ADVISORY_CACHE_TTL_SECONDS = 25 * 60  # 25 minutes
PROJECT_ROOT = Path(__file__).resolve().parents[3]

_VALID_ALERT_SEVERITIES = {"warning", "caution", "ok"}

_WEATHER_ALERT_SYSTEM_PROMPT = """You are KrishiMitra's agricultural weather-alert advisor.
Generate ONE concise, farmer-friendly alert for the specified crop and growth stage based on the live weather readings and reference excerpts.

STRICT RULES:
1. Only mention diseases, pests, or physiological risks that genuinely affect the requested `{crop}` during the `{growth_stage}` stage (e.g., never mention tomato Early Blight for Cotton, and never mention cotton lint staining for Chilli).
2. Ground your advice in the provided reference excerpts when available. Do NOT invent chemical dosages.
3. Keep `title` short (4-9 words) and crop-specific.
4. Keep `message` to exactly 2 concise sentences: sentence 1 explains the weather-driven risk for this crop and stage; sentence 2 gives concrete preventive action.
5. Set `severity` to exactly one of: "warning" (high risk), "caution" (moderate risk), or "ok" (favorable conditions).
6. Output ONLY a valid JSON object matching this exact schema:
{
  "title": "Short crop-specific alert headline",
  "message": "Two concise sentences giving the risk and concrete preventive action.",
  "severity": "warning"
}
7. Write `title` and `message` strictly in the requested language (natural Telugu script when language is Telugu, English otherwise). Keep JSON keys and `severity` exact English values.
"""

# In-memory cache: key -> (monotonic_timestamp, WeatherResponse)
_weather_cache: dict[str, tuple[float, WeatherResponse]] = {}
# Separate in-memory cache for RAG+LLM crop advisories:
# (location_key, crop_lower, stage_lower, lang) -> (monotonic_timestamp, list[WeatherCropAlert])
_advisory_cache: dict[tuple[str, str, str, str], tuple[float, list[WeatherCropAlert]]] = {}


def _ensure_project_root_on_path() -> None:
    root_str = str(PROJECT_ROOT)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)


def _normalize_location_key(
    lat: Optional[float],
    lon: Optional[float],
    location: Optional[str],
) -> str:
    if location is not None:
        return " ".join(location.strip().lower().split())
    assert lat is not None and lon is not None
    return f"{round(lat, 3)},{round(lon, 3)}"


def _normalize_crop_for_rag(crop: str) -> str:
    cleaned = crop.strip().lower()
    return "chilli" if cleaned == "chili" else cleaned


def _generate_crop_advisory_sync(
    *,
    weather: WeatherResponse,
    crop: str,
    growth_stage: str,
    language: str,
) -> list[WeatherCropAlert]:
    """Generate a crop- and growth-stage-specific alert using RAGAdvisorService + Groq LLM."""
    _ensure_project_root_on_path()

    try:
        from ai_service.groq_client import (
            GroqClientWrapper,
            GroqConfigurationError,
            extract_json_object,
        )
        from ai_service.modules.rag_pipeline import RAGAdvisorService
    except Exception as exc:
        logger.warning("RAG/Groq modules unavailable for weather alert (%s): %s", type(exc).__name__, exc)
        return []

    temp = round(weather.current.temperature_2m, 1)
    humidity = round(weather.current.relative_humidity_2m, 1)
    wind = round(weather.current.wind_speed_10m, 1)
    rain_chance = round(
        float(weather.forecast[0].precipitation_probability_max or 0.0)
        if weather.forecast
        else 0.0,
        1,
    )

    rag_query = (
        f"{crop} {growth_stage} disease risk and preventive measures for "
        f"temperature {temp}C, humidity {humidity}%, rain chance {rain_chance}%, wind {wind} km/h"
    )

    try:
        groq_client = GroqClientWrapper()
    except GroqConfigurationError as exc:
        logger.warning("Skipping LLM weather advisory (%s): %s", type(exc).__name__, exc)
        return []

    context_excerpts: list[str] = []
    try:
        advisor = RAGAdvisorService(groq_client=groq_client)
        retrieved = advisor.retrieve(
            rag_query,
            top_k=3,
            crop=_normalize_crop_for_rag(crop),
        )
        for item in retrieved:
            snippet = " ".join(item.chunk.text.split())[:500]
            context_excerpts.append(
                f"[{item.source_id}] ({item.chunk.source_title}, p.{item.chunk.page_number}): {snippet}"
            )
    except Exception as exc:
        logger.warning(
            "RAG retrieval skipped for weather alert crop='%s' stage='%s' (%s): %s",
            crop,
            growth_stage,
            type(exc).__name__,
            exc,
        )

    lang_label = "Telugu (తెలుగు script)" if language == "te" else "English"
    context_block = (
        "\n".join(context_excerpts)
        if context_excerpts
        else "No reference excerpts retrieved; rely strictly on verified agronomy for this crop and stage."
    )
    user_prompt = (
        f"Output language: {lang_label}\n"
        f"Crop: {crop}\n"
        f"Growth stage: {growth_stage}\n"
        f"Live weather: temperature={temp}C, humidity={humidity}%, "
        f"rain_chance_12h={rain_chance}%, wind_speed={wind} km/h\n\n"
        f"Reference excerpts:\n{context_block}"
    )

    try:
        raw_response = groq_client.chat_completion(
            model=groq_client.settings.groq_llm_model,
            messages=[
                {"role": "system", "content": _WEATHER_ALERT_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
            max_tokens=512,
            json_mode=True,
        )
        parsed = extract_json_object(raw_response)
    except Exception as exc:
        logger.warning(
            "LLM weather advisory generation failed for crop='%s' stage='%s' (%s): %s",
            crop,
            growth_stage,
            type(exc).__name__,
            exc,
        )
        return []

    title = str(parsed.get("title") or "").strip()
    message = str(parsed.get("message") or "").strip()
    severity = str(parsed.get("severity") or "caution").strip().lower()
    if severity not in _VALID_ALERT_SEVERITIES:
        severity = "caution"

    if not title or not message:
        logger.warning(
            "LLM weather advisory missing title/message for crop='%s' stage='%s'.",
            crop,
            growth_stage,
        )
        return []

    return [WeatherCropAlert(title=title, message=message, severity=severity)]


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


def _extract_next_12h_rain_chance(
    hours: Any,
    reference_epoch: Any,
) -> float:
    """Return max `chance_of_rain` across the next 12 hourly entries from WeatherAPI."""
    if not isinstance(hours, list) or not hours:
        return 0.0

    try:
        ref = int(reference_epoch)
    except (TypeError, ValueError):
        ref = None

    if ref is not None:
        upcoming = [
            h
            for h in hours
            if isinstance(h, dict)
            and isinstance(h.get("time_epoch"), (int, float))
            and h["time_epoch"] >= ref
        ]
        window = upcoming[:12] if upcoming else hours[:12]
    else:
        window = hours[:12]

    chances: list[float] = []
    for entry in window:
        if not isinstance(entry, dict):
            continue
        raw_val = entry.get("chance_of_rain")
        if raw_val is None:
            continue
        try:
            chances.append(float(raw_val))
        except (TypeError, ValueError):
            continue

    return max(chances) if chances else 0.0


async def _fetch_weatherapi(
    http_client: httpx.AsyncClient,
    *,
    api_key: str,
    lat: Optional[float],
    lon: Optional[float],
    location: Optional[str],
    language: str,
) -> WeatherResponse:
    """Fetch current weather and 1-day forecast from WeatherAPI.com and map to WeatherResponse."""
    query = location if location is not None else f"{lat},{lon}"
    try:
        response = await http_client.get(
            WEATHERAPI_FORECAST_URL,
            params={
                "key": api_key,
                "q": query,
                "days": 1,
                "aqi": "no",
                "alerts": "no",
            },
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.TimeoutException as exc:
        logger.warning("WeatherAPI request timed out for query '%s'", query)
        raise WeatherTimeoutError("Weather service timed out. Please try again.") from exc
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        logger.warning("WeatherAPI returned HTTP %s for query '%s'", status_code, query)
        if status_code == 429:
            raise WeatherRateLimitError(
                "Weather service is temporarily rate-limited."
            ) from exc
        if status_code == 400:
            try:
                err_body = exc.response.json()
                err_code = (err_body.get("error") or {}).get("code")
            except ValueError:
                err_code = None
            if err_code == 1006:
                raise LocationNotFoundError(f"Location '{query}' was not found.") from exc
        raise WeatherUpstreamError(
            "Weather service returned an error. Please try again later."
        ) from exc
    except (httpx.RequestError, ValueError) as exc:
        logger.warning(
            "WeatherAPI request failed for query '%s' (%s): %s",
            query,
            type(exc).__name__,
            exc,
        )
        raise WeatherUpstreamError(
            "Unable to reach the weather service. Please try again later."
        ) from exc

    if not isinstance(payload, dict):
        raise WeatherUpstreamError("Unexpected response format from WeatherAPI.")

    raw_loc = payload.get("location")
    raw_current = payload.get("current")
    raw_forecast = payload.get("forecast")
    forecast_days_list = raw_forecast.get("forecastday") if isinstance(raw_forecast, dict) else None
    if (
        not isinstance(raw_loc, dict)
        or not isinstance(raw_current, dict)
        or not isinstance(forecast_days_list, list)
        or not forecast_days_list
        or not isinstance(forecast_days_list[0], dict)
    ):
        raise WeatherUpstreamError("Incomplete weather data returned by WeatherAPI.")

    first_day = forecast_days_list[0]
    day_block = first_day.get("day") if isinstance(first_day.get("day"), dict) else {}
    hours_block = first_day.get("hour")
    reference_epoch = raw_current.get("last_updated_epoch") or raw_loc.get("localtime_epoch")
    rain_chance_12h = _extract_next_12h_rain_chance(hours_block, reference_epoch)

    try:
        precip_mm = float(raw_current.get("precip_mm", 0.0) or 0.0)
        current = CurrentWeatherConditions(
            time=str(raw_current.get("last_updated") or raw_loc.get("localtime") or ""),
            temperature_2m=float(raw_current["temp_c"]),
            relative_humidity_2m=float(raw_current["humidity"]),
            precipitation=precip_mm,
            rain=precip_mm,
            wind_speed_10m=float(raw_current["wind_kph"]),
        )
        resolved_location = WeatherLocation(
            name=str(raw_loc.get("name") or location or ""),
            latitude=float(raw_loc.get("lat", lat if lat is not None else 0.0)),
            longitude=float(raw_loc.get("lon", lon if lon is not None else 0.0)),
            country=raw_loc.get("country"),
            admin1=raw_loc.get("region"),
            timezone=raw_loc.get("tz_id"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise WeatherUpstreamError("Malformed weather values returned by WeatherAPI.") from exc

    def _opt_float(val: Any) -> Optional[float]:
        if val is None:
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    forecast_items = [
        DailyForecastItem(
            date=str(first_day.get("date") or ""),
            temperature_2m_max=_opt_float(day_block.get("maxtemp_c")),
            temperature_2m_min=_opt_float(day_block.get("mintemp_c")),
            precipitation_sum=_opt_float(day_block.get("totalprecip_mm")),
            precipitation_probability_max=rain_chance_12h,
            wind_speed_10m_max=_opt_float(day_block.get("maxwind_kph")),
        )
    ]

    return WeatherResponse(
        source="weatherapi",
        location=resolved_location,
        current_units=CurrentWeatherUnits(
            time="iso8601",
            temperature_2m="°C",
            relative_humidity_2m="%",
            precipitation="mm",
            rain="mm",
            wind_speed_10m="km/h",
        ),
        current=current,
        forecast_units=DailyForecastUnits(
            time="iso8601",
            temperature_2m_max="°C",
            temperature_2m_min="°C",
            precipitation_sum="mm",
            precipitation_probability_max="%",
            wind_speed_10m_max="km/h",
        ),
        forecast=forecast_items,
        advisory_notes=_build_advisory_notes(current, forecast_items, language),
    )


async def get_weather_advisory(
    *,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    location: Optional[str] = None,
    language: str = "en",
    crop: Optional[str] = None,
    growth_stage: Optional[str] = None,
    forecast_days: int = 5,
    client: Optional[httpx.AsyncClient] = None,
) -> WeatherResponse:
    """Fetch current weather and forecast (WeatherAPI if keyed, else Open-Meteo) with TTL caching."""
    validated_lat, validated_lon, validated_location = validate_weather_query(lat, lon, location)
    lang = "te" if language.strip().lower() == "te" else "en"
    weather_api_key = os.getenv("WEATHER_API_KEY", "").strip()
    cache_key = _build_cache_key(validated_lat, validated_lon, validated_location, lang)
    cached_entry = _weather_cache.get(cache_key)
    now = time.monotonic()

    result: Optional[WeatherResponse] = None
    if cached_entry is not None and (now - cached_entry[0]) < WEATHER_CACHE_TTL_SECONDS:
        logger.info("Serving cached weather response for key '%s'.", cache_key)
        result = cached_entry[1]

    async def _execute(http_client: httpx.AsyncClient) -> WeatherResponse:
        if weather_api_key:
            return await _fetch_weatherapi(
                http_client,
                api_key=weather_api_key,
                lat=validated_lat,
                lon=validated_lon,
                location=validated_location,
                language=lang,
            )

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

    if result is None:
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
                result = cached_entry[1]
            else:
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
        else:
            _weather_cache[cache_key] = (time.monotonic(), result)

    cleaned_crop = (crop or "").strip()
    cleaned_stage = (growth_stage or "").strip() or "vegetative"
    if cleaned_crop and result.source != "open-meteo-fallback":
        location_key = _normalize_location_key(validated_lat, validated_lon, validated_location)
        advisory_key = (location_key, cleaned_crop.lower(), cleaned_stage.lower(), lang)
        cached_advisory = _advisory_cache.get(advisory_key)
        adv_now = time.monotonic()
        if (
            cached_advisory is not None
            and (adv_now - cached_advisory[0]) < ADVISORY_CACHE_TTL_SECONDS
        ):
            logger.info("Serving cached weather advisory for key %s.", advisory_key)
            crop_alerts = cached_advisory[1]
        else:
            try:
                crop_alerts = await run_in_threadpool(
                    _generate_crop_advisory_sync,
                    weather=result,
                    crop=cleaned_crop,
                    growth_stage=cleaned_stage,
                    language=lang,
                )
            except Exception as exc:
                logger.warning(
                    "Unexpected error generating crop weather advisory for %s (%s): %s",
                    advisory_key,
                    type(exc).__name__,
                    exc,
                )
                crop_alerts = []
            if crop_alerts:
                _advisory_cache[advisory_key] = (time.monotonic(), crop_alerts)
        if crop_alerts:
            return result.model_copy(update={"crop_alerts": crop_alerts})

    return result
