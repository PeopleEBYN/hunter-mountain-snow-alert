
import os
import json
import math
import requests
import time
import re
import html

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


# ============================================================
# CONFIGURATION
# ============================================================

TIMEZONE = ZoneInfo("America/New_York")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

TEST_MODE = os.getenv("TEST_MODE", "false").lower() == "true"

SNOW_ALERT_THRESHOLD_IN = 0.5
REPEAT_ALERT_INCREMENT_IN = 0.75

FORECAST_HOURS = 72

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

STATE_FILE = "snow_state.json"


# ============================================================
# HUNTER MOUNTAIN LOCATIONS
# Approximate forecast locations
# ============================================================

LOCATIONS = {
    "Base": {
        "latitude": 42.2045,
        "longitude": -74.2107,
        "elevation_m": 488,
        "elevation_ft": 1600,
    },
    "Summit": {
        "latitude": 42.1805,
        "longitude": -74.2300,
        "elevation_m": 975,
        "elevation_ft": 3200,
    },
}


# ============================================================
# STATE MANAGEMENT
# ============================================================

def load_state():
    """Load alert state from JSON file."""

    if not os.path.exists(STATE_FILE):
        return {
            "locations": {
                name: {
                    "active_alert": False,
                    "last_alert_inches": 0.0,
                }
                for name in LOCATIONS
            }
        }

    try:
        with open(STATE_FILE, "r") as file:
            state = json.load(file)

        # Handle older state file formats
        if "locations" not in state:
            old_state = state

            state = {
                "locations": {
                    name: {
                        "active_alert": False,
                        "last_alert_inches": 0.0,
                    }
                    for name in LOCATIONS
                }
            }

            # Preserve old alert state under Base
            if "active_alert" in old_state:
                state["locations"]["Base"] = {
                    "active_alert": old_state.get(
                        "active_alert", False
                    ),
                    "last_alert_inches": old_state.get(
                        "last_alert_inches", 0.0
                    ),
                }

        # Make sure both locations exist
        for name in LOCATIONS:
            state["locations"].setdefault(
                name,
                {
                    "active_alert": False,
                    "last_alert_inches": 0.0,
                },
            )

        return state

    except (json.JSONDecodeError, OSError):
        return {
            "locations": {
                name: {
                    "active_alert": False,
                    "last_alert_inches": 0.0,
                }
                for name in LOCATIONS
            }
        }


def save_state(state):
    """Save alert state."""

    with open(STATE_FILE, "w") as file:
        json.dump(state, file, indent=4)


# ============================================================
# WET-BULB TEMPERATURE
# Stull approximation
# ============================================================

def calculate_wet_bulb(temp_f, relative_humidity):
    """
    Estimate wet-bulb temperature using the Stull approximation.

    Inputs:
        temp_f: Temperature in Fahrenheit
        relative_humidity: Relative humidity in percent

    Output:
        Wet-bulb temperature in Fahrenheit
    """

    temp_c = (temp_f - 32) * 5 / 9
    rh = max(1, min(relative_humidity, 100))

    wet_bulb_c = (
        temp_c * math.atan(
            0.151977 * math.sqrt(rh + 8.313659)
        )
        + math.atan(temp_c + rh)
        - math.atan(rh - 1.676331)
        + 0.00391838 * rh ** 1.5
        * math.atan(0.023101 * rh)
        - 4.686035
    )

    return wet_bulb_c * 9 / 5 + 32


# ============================================================
# SNOWMAKING CONDITIONS
# ============================================================

def assess_snowmaking(wet_bulb_f):
    """Classify snowmaking conditions based on wet-bulb temperature."""

    if wet_bulb_f <= 10:
        return "Excellent", 5

    elif wet_bulb_f <= 20:
        return "Ideal", 5

    elif wet_bulb_f <= 25:
        return "Very favorable", 4

    elif wet_bulb_f <= 27:
        return "Marginal", 2

    else:
        return "Unfavorable", 0


def analyze_snowmaking(forecast_hours):
    """Analyze snowmaking opportunities during the forecast."""

    favorable_hours = 0
    ideal_hours = 0
    marginal_hours = 0

    favorable_windows = []
    current_window = []

    wet_bulb_values = []

    for hour in forecast_hours:

        wet_bulb = calculate_wet_bulb(
            hour["temperature"],
            hour["humidity"],
        )

        wet_bulb_values.append(wet_bulb)

        if wet_bulb <= 20:
            ideal_hours += 1
            favorable_hours += 1
            current_window.append(hour["time"])

        elif wet_bulb <= 25:
            favorable_hours += 1
            current_window.append(hour["time"])

        elif wet_bulb <= 27:
            marginal_hours += 1

            # Marginal hours are not included in favorable windows
            if current_window:
                favorable_windows.append(current_window)
                current_window = []

        else:
            if current_window:
                favorable_windows.append(current_window)
                current_window = []

    if current_window:
        favorable_windows.append(current_window)

    longest_window = max(
        (len(window) for window in favorable_windows),
        default=0,
    )

    average_wet_bulb = (
        sum(wet_bulb_values) / len(wet_bulb_values)
        if wet_bulb_values
        else None
    )

    return {
        "favorable_hours": favorable_hours,
        "ideal_hours": ideal_hours,
        "marginal_hours": marginal_hours,
        "longest_window": longest_window,
        "average_wet_bulb": average_wet_bulb,
        "snowmaking_windows": favorable_windows,
    }


# ============================================================
# SKI QUALITY RATING
# ============================================================

def calculate_ski_quality(
    snowfall_inches,
    average_temp,
    average_wind,
    max_gust,
    rain_inches,
    snowmaking_favorable_hours,
):
    """
    Estimate ski quality from 1 to 5 stars.

    Weighted scoring:
        Natural snowfall: 35%
        Temperature:       25%
        Wind:              15%
        Rain:              10%
        Snowmaking:        15%

    This is a forecast-based estimate, not a report
    of actual trail conditions.
    """

    # --------------------------------------------------------
    # Natural snowfall score
    # --------------------------------------------------------

    if snowfall_inches >= 12:
        snow_score = 5
    elif snowfall_inches >= 6:
        snow_score = 4
    elif snowfall_inches >= 3:
        snow_score = 3
    elif snowfall_inches >= 1:
        snow_score = 2
    elif snowfall_inches >= 0.5:
        snow_score = 1
    else:
        snow_score = 0

    # --------------------------------------------------------
    # Temperature score
    # --------------------------------------------------------

    if average_temp <= 25:
        temp_score = 5
    elif average_temp <= 32:
        temp_score = 4
    elif average_temp <= 38:
        temp_score = 3
    elif average_temp <= 45:
        temp_score = 2
    else:
        temp_score = 1

    # --------------------------------------------------------
    # Wind score
    # --------------------------------------------------------

    if average_wind <= 5 and max_gust <= 15:
        wind_score = 5
    elif average_wind <= 10 and max_gust <= 25:
        wind_score = 4
    elif average_wind <= 15 and max_gust <= 35:
        wind_score = 3
    elif average_wind <= 20:
        wind_score = 2
    else:
        wind_score = 1

    # --------------------------------------------------------
    # Rain score
    # --------------------------------------------------------

    if rain_inches <= 0:
        rain_score = 5
    elif rain_inches < 0.1:
        rain_score = 4
    elif rain_inches < 0.25:
        rain_score = 3
    elif rain_inches < 0.5:
        rain_score = 2
    else:
        rain_score = 0

    # --------------------------------------------------------
    # Snowmaking score
    # --------------------------------------------------------

    if snowmaking_favorable_hours >= 36:
        snowmaking_score = 5
    elif snowmaking_favorable_hours >= 24:
        snowmaking_score = 4
    elif snowmaking_favorable_hours >= 12:
        snowmaking_score = 3
    elif snowmaking_favorable_hours >= 6:
        snowmaking_score = 2
    elif snowmaking_favorable_hours > 0:
        snowmaking_score = 1
    else:
        snowmaking_score = 0

    # --------------------------------------------------------
    # Weighted overall rating
    # --------------------------------------------------------

    weighted_score = (
        snow_score * 0.35
        + temp_score * 0.25
        + wind_score * 0.15
        + rain_score * 0.10
        + snowmaking_score * 0.15
    )

    stars = max(1, min(5, round(weighted_score)))

    return {
        "stars": stars,
        "weighted_score": weighted_score,
        "snow_score": snow_score,
        "temp_score": temp_score,
        "wind_score": wind_score,
        "rain_score": rain_score,
        "snowmaking_score": snowmaking_score,
    }


# ============================================================
# FETCH WEATHER FORECAST
# ============================================================

def get_forecast(location_name, location):
    """Fetch and analyze forecast for a specific location."""

    print(f"Checking Hunter Mountain {location_name} forecast...")

    params = {
        "latitude": location["latitude"],
        "longitude": location["longitude"],
        "elevation": location["elevation_m"],
        "hourly": (
            "snowfall,rain,temperature_2m,"
            "relative_humidity_2m,"
            "wind_speed_10m,wind_gusts_10m"
        ),
        "forecast_days": 4,
        "timezone": "America/New_York",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
    }


    # Retry Open-Meteo requests if the connection times out
    max_attempts = 3
    data = None

    for attempt in range(1, max_attempts + 1):
        try:
            print(
                f"Connecting to Open-Meteo "
                f"(attempt {attempt}/{max_attempts})..."
            )

            response = requests.get(
                OPEN_METEO_URL,
                params=params,
                timeout=(15, 60),
            )

            # Retry temporary server errors
            if response.status_code in (429, 500, 502, 503, 504):
                if attempt < max_attempts:
                    print(
                        f"Open-Meteo returned "
                        f"{response.status_code}. Retrying..."
                    )
                    time.sleep(5 * attempt)
                    continue

            response.raise_for_status()
            data = response.json()

            print("Open-Meteo forecast retrieved successfully.")
            break

        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
        ) as error:

            if attempt == max_attempts:
                raise RuntimeError(
                    f"Could not retrieve the {location_name} "
                    f"forecast after {max_attempts} attempts: {error}"
                ) from error

            wait_seconds = 5 * attempt

            print(
                f"Connection failed: {error}. "
                f"Retrying in {wait_seconds} seconds..."
            )

            time.sleep(wait_seconds)

    hourly = data["hourly"]

    times = hourly["time"]
    snowfall_values = hourly["snowfall"]
    rain_values = hourly["rain"]
    temperatures = hourly["temperature_2m"]
    humidity_values = hourly["relative_humidity_2m"]
    wind_values = hourly["wind_speed_10m"]
    gust_values = hourly["wind_gusts_10m"]

    # --------------------------------------------------------
    # Determine the snowfall units returned by the API
    # --------------------------------------------------------

    snowfall_unit = (
        data.get("hourly_units", {})
        .get("snowfall", "cm")
    )

    print(f"Snowfall API unit: {snowfall_unit}")

    # --------------------------------------------------------
    # Build hourly forecast data
    # --------------------------------------------------------

    now = datetime.now(TIMEZONE)
    end_time = now + timedelta(hours=FORECAST_HOURS)

    forecast_hours = []

    for i, time_string in enumerate(times):

        forecast_time = datetime.fromisoformat(time_string)

        # Open-Meteo returns local timestamps when timezone
        # is specified. Attach the local timezone.
        if forecast_time.tzinfo is None:
            forecast_time = forecast_time.replace(
                tzinfo=TIMEZONE
            )

        if now <= forecast_time < end_time:

            forecast_hours.append({
                "time": forecast_time,
                "snow": snowfall_values[i],
                "rain": rain_values[i],
                "temperature": temperatures[i],
                "humidity": humidity_values[i],
                "wind": wind_values[i],
                "gust": gust_values[i],
            })

    if not forecast_hours:
        raise RuntimeError(
            f"No forecast hours available for {location_name}"
        )

    # --------------------------------------------------------
    # SNOWFALL UNIT IMPROVEMENT
    #
    # Detect whether the API returns snowfall in inches
    # or centimeters. Convert to inches only when needed.
    # --------------------------------------------------------

    snowfall_total = sum(
        hour["snow"] for hour in forecast_hours
    )

    if "inch" in snowfall_unit.lower():
        snowfall_inches = snowfall_total
    else:
        snowfall_inches = snowfall_total / 2.54

    # --------------------------------------------------------
    # Rain
    # --------------------------------------------------------

    rain_inches = sum(
        hour["rain"] for hour in forecast_hours
    )

    # --------------------------------------------------------
    # Temperature, wind, and gust analysis
    # --------------------------------------------------------

    average_temp = sum(
        hour["temperature"]
        for hour in forecast_hours
    ) / len(forecast_hours)

    average_wind = sum(
        hour["wind"]
        for hour in forecast_hours
    ) / len(forecast_hours)

    max_gust = max(
        hour["gust"]
        for hour in forecast_hours
    )

    average_humidity = sum(
        hour["humidity"]
        for hour in forecast_hours
    ) / len(forecast_hours)

    # Temperature during snowfall
    snow_hours = [
        hour
        for hour in forecast_hours
        if hour["snow"] > 0
    ]

    if snow_hours:
        average_temp_during_snow = sum(
            hour["temperature"]
            for hour in snow_hours
        ) / len(snow_hours)
    else:
        average_temp_during_snow = None

    # --------------------------------------------------------
    # Snowmaking analysis
    # --------------------------------------------------------

    snowmaking = analyze_snowmaking(
        forecast_hours
    )

    # --------------------------------------------------------
    # Ski quality
    # --------------------------------------------------------

    ski_quality = calculate_ski_quality(
        snowfall_inches=snowfall_inches,
        average_temp=average_temp,
        average_wind=average_wind,
        max_gust=max_gust,
        rain_inches=rain_inches,
        snowmaking_favorable_hours=(
            snowmaking["favorable_hours"]
        ),
    )

    # --------------------------------------------------------
    # Powder potential
    # --------------------------------------------------------

    powder_potential = (
        snowfall_inches >= 6
        and average_temp_during_snow is not None
        and average_temp_during_snow <= 28
    )

    # --------------------------------------------------------
    # Return forecast results
    # --------------------------------------------------------

    return {
        "location": location_name,
        "elevation_ft": location["elevation_ft"],
        "snowfall_inches": snowfall_inches,
        "rain_inches": rain_inches,
        "average_temp": average_temp,
        "average_temp_during_snow": (
            average_temp_during_snow
        ),
        "average_humidity": average_humidity,
        "average_wind": average_wind,
        "max_gust": max_gust,
        "snowmaking": snowmaking,
        "ski_quality": ski_quality,
        "powder_potential": powder_potential,
        "forecast_hours": forecast_hours,
        "snowfall_unit_original": snowfall_unit,
    }



# ============================================================
# OFFICIAL HUNTER MOUNTAIN SNOW REPORT
# ============================================================

HUNTER_SNOW_REPORT_URL = (
    "https://www.huntermtn.com/the-mountain/"
    "mountain-conditions/snow-and-weather-report.aspx"
)


def _find_numeric_value_by_keys(value, wanted_keys):
    """Search nested page data for a numeric value under known field names."""
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if normalized in wanted_keys and item not in (None, ""):
                try:
                    return float(str(item).replace(",", "").replace('"', "").strip())
                except (TypeError, ValueError):
                    pass
        for item in value.values():
            found = _find_numeric_value_by_keys(item, wanted_keys)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_numeric_value_by_keys(item, wanted_keys)
            if found is not None:
                return found
    return None


def _extract_hunter_report_from_html(page_html):
    """Extract resort values from page text or embedded structured data."""
    decoded = html.unescape(page_html)
    report = {
        "base_depth_inches": None,
        "snowfall_24h_inches": None,
        "current_temperature_f": None,
        "weather_description": None,
        "report_updated": None,
    }

    # First inspect JSON objects embedded in the page's scripts or data blobs.
    # The public page may hydrate its report widget from structured page data.
    for match in re.finditer(r"\{.{0,20000}?\}", decoded, flags=re.DOTALL):
        candidate = match.group(0)
        if not any(term in candidate.lower() for term in ("snow", "base", "depth")):
            continue
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if report["base_depth_inches"] is None:
            report["base_depth_inches"] = _find_numeric_value_by_keys(
                data, {"basedepth", "snowdepth", "base_depth_inches", "basedepthinches"}
            )
        if report["snowfall_24h_inches"] is None:
            report["snowfall_24h_inches"] = _find_numeric_value_by_keys(
                data, {"24hoursnowfall", "snowfall24h", "snowfall24hour", "24hoursnowfallinches"}
            )

    # Also inspect readable page text. Match a value near the relevant label;
    # never infer a value from a forecast or from unrelated page numbers.
    visible_text = re.sub(r"<script\b[^>]*>.*?</script>", " ", decoded, flags=re.IGNORECASE | re.DOTALL)
    visible_text = re.sub(r"<style\b[^>]*>.*?</style>", " ", visible_text, flags=re.IGNORECASE | re.DOTALL)
    visible_text = re.sub(r"<[^>]+>", " ", visible_text)
    visible_text = re.sub(r"\s+", " ", visible_text)

    number = r"([0-9]+(?:\.[0-9]+)?)\s*(?:inches|inch|in\.?|\")?"
    if report["base_depth_inches"] is None:
        patterns = [
            rf"(?:base\s*(?:depth|snow\s*depth)|snow\s*depth)\s*[:\-]?\s*{number}",
            rf"{number}\s*(?:of\s*)?(?:base\s*)?depth",
        ]
        for pattern in patterns:
            found = re.search(pattern, visible_text, flags=re.IGNORECASE)
            if found:
                report["base_depth_inches"] = float(found.group(1))
                break

    if report["snowfall_24h_inches"] is None:
        patterns = [
            rf"(?:24\s*[- ]?hour|last\s*24\s*hours?)\s*(?:snowfall|snow)\s*[:\-]?\s*{number}",
            rf"(?:snowfall|snow)\s*(?:in\s*)?(?:last\s*)?24\s*[- ]?hours?\s*[:\-]?\s*{number}",
        ]
        for pattern in patterns:
            found = re.search(pattern, visible_text, flags=re.IGNORECASE)
            if found:
                report["snowfall_24h_inches"] = float(found.group(1))
                break

    # Report timestamp is optional and only included if an explicit label exists.
    updated = re.search(
        r"(?:last\s*updated|report\s*updated|updated)\s*[:\-]?\s*([^|]{3,60})",
        visible_text,
        flags=re.IGNORECASE,
    )
    if updated:
        report["report_updated"] = updated.group(1).strip()

    if report["base_depth_inches"] is None and report["snowfall_24h_inches"] is None:
        return None
    return report


def get_hunter_official_snow_report():
    """Read Hunter's public snow-report webpage, not the retired/unavailable API."""
    print("Retrieving official Hunter Mountain snow report from its public webpage...")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    for attempt in range(1, 4):
        try:
            response = requests.get(
                HUNTER_SNOW_REPORT_URL,
                headers=headers,
                timeout=(15, 45),
            )
            print(
                "Hunter webpage response: "
                f"HTTP {response.status_code}; "
                f"Content-Type={response.headers.get('Content-Type', 'unknown')}; "
                f"Body length={len(response.text)} characters."
            )
            response.raise_for_status()
            report = _extract_hunter_report_from_html(response.text)
            if report is None:
                print(
                    "Hunter webpage loaded, but the official Base Depth and "
                    "24-hour snowfall values were not present in the returned HTML. "
                    "The page may load these values dynamically in the browser."
                )
                return None

            print(
                "Official Hunter report values extracted: "
                f"Base depth={report.get('base_depth_inches')}; "
                f"24-hour snowfall={report.get('snowfall_24h_inches')}."
            )
            return report

        except requests.exceptions.Timeout as error:
            if attempt < 3:
                wait_seconds = 5 * attempt
                print(f"Hunter webpage timed out: {error}; retrying in {wait_seconds}s...")
                time.sleep(wait_seconds)
            else:
                print(f"Could not retrieve Hunter's official webpage: {error}")
        except requests.exceptions.RequestException as error:
            print(f"Could not retrieve Hunter's official webpage: {error}")
            break
    return None


def format_official_snow_report(report):
    """Format official resort-reported values without assuming they exist."""
    if not report:
        return (
            "🏔️ <b>OFFICIAL HUNTER SNOW REPORT</b>\n"
            "Currently unavailable.\n\n"
        )

    base_depth = report.get("base_depth_inches")
    snowfall_24h = report.get("snowfall_24h_inches")
    temperature = report.get("current_temperature_f")
    weather = report.get("weather_description")
    report_updated = report.get("report_updated")

    base_text = f'{base_depth:.1f}"' if base_depth is not None else "N/A"
    snowfall_text = (
        f'{snowfall_24h:.1f}"' if snowfall_24h is not None else "N/A"
    )

    lines = [
        "🏔️ <b>OFFICIAL HUNTER SNOW REPORT</b>",
        f"Resort base depth: <b>{base_text}</b>",
        f"24-hour snowfall: <b>{snowfall_text}</b>",
    ]

    if temperature is not None:
        lines.append(f"Resort-reported temperature: {temperature:.1f}°F")
    if weather:
        lines.append(f"Current conditions: {weather}")
    if report_updated:
        lines.append(f"Hunter report updated: {report_updated}")

    lines.append("Source: Hunter Mountain official snow-report webpage")
    return "\n".join(lines) + "\n\n"


# ============================================================
# FORMAT TELEGRAM REPORT
# ============================================================

def format_location_report(forecast):
    """Format forecast for Telegram."""

    snowmaking = forecast["snowmaking"]
    ski_quality = forecast["ski_quality"]

    stars = "⭐" * ski_quality["stars"]

    powder_text = (
        "❄️ POWDER POTENTIAL"
        if forecast["powder_potential"]
        else "—"
    )

    average_wet_bulb = snowmaking["average_wet_bulb"]

    wet_bulb_text = (
        f"{average_wet_bulb:.1f}°F"
        if average_wet_bulb is not None
        else "N/A"
    )

    temp_during_snow = (
        f"{forecast['average_temp_during_snow']:.1f}°F"
        if forecast["average_temp_during_snow"] is not None
        else "N/A"
    )

    return (
        f"📍 <b>{forecast['location']}</b> "
        f"({forecast['elevation_ft']:,} ft)\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"❄️ Snowfall next 72h: "
        f"<b>{forecast['snowfall_inches']:.1f}\"</b>\n"
        f"🌧️ Rain: {forecast['rain_inches']:.2f}\"\n"
        f"🌡️ Average temperature: "
        f"{forecast['average_temp']:.1f}°F\n"
        f"🌡️ Temp during snow: {temp_during_snow}\n"
        f"💨 Average wind: "
        f"{forecast['average_wind']:.1f} mph\n"
        f"💨 Maximum gust: "
        f"{forecast['max_gust']:.1f} mph\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🎿 Ski quality: <b>{stars}</b>\n"
        f"{powder_text}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🧊 <b>Snowmaking Potential</b>\n"
        f"Average wet-bulb: {wet_bulb_text}\n"
        f"Favorable hours: "
        f"{snowmaking['favorable_hours']}h\n"
        f"Ideal hours: "
        f"{snowmaking['ideal_hours']}h\n"
        f"Marginal hours: "
        f"{snowmaking['marginal_hours']}h\n"
        f"Longest favorable window: "
        f"{snowmaking['longest_window']}h"
    )


def format_telegram_message(forecasts, alert_type, official_snow_report=None):
    """Create the complete Telegram message."""

    now = datetime.now(TIMEZONE).strftime(
        "%b %d, %I:%M %p"
    )

    message = (
        f"🏔️ <b>HUNTER MOUNTAIN SNOW ALERT</b>\n"
        f"{alert_type}\n"
        f"🕒 Updated: {now}\n\n"
    )

    message += format_official_snow_report(official_snow_report)

    for forecast in forecasts:
        message += (
            format_location_report(forecast)
            + "\n\n"
        )

    message += (
        "━━━━━━━━━━━━━━━━━━\n"
        "📊 Forecast-based estimates from Open-Meteo.\n"
        "Snowmaking potential does not confirm active "
        "snowmaking or trail openings."
    )

    return message


# ============================================================
# SEND TELEGRAM MESSAGE
# ============================================================

def send_telegram_message(message):
    """Send a Telegram message to the configured chat."""

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "Telegram credentials are missing. "
            "Check TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
        )

    telegram_url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    )

    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
    }

    response = requests.post(
        telegram_url,
        json=payload,
        timeout=30,
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(
            f"Telegram API error: {result}"
        )

    print("Telegram message sent successfully.")


# ============================================================
# ALERT LOGIC
# ============================================================

def should_send_alert(forecast, location_state):
    """
    Determine whether snowfall alert should be sent.

    First alert:
        Forecast snowfall reaches threshold.

    Update alert:
        Forecast increases by REPEAT_ALERT_INCREMENT
        compared with the last notification.

    Reset:
        Forecast drops below threshold.
    """

    snow_inches = forecast["snowfall_inches"]

    if snow_inches < SNOW_ALERT_THRESHOLD_IN:

        location_state["active_alert"] = False
        location_state["last_alert_inches"] = 0.0

        return False

    # First alert
    if not location_state["active_alert"]:

        location_state["active_alert"] = True
        location_state["last_alert_inches"] = snow_inches

        return True

    # Additional snowfall forecast
    last_alert_inches = (
        location_state.get("last_alert_inches", 0.0)
    )

    if (
        snow_inches
        >= last_alert_inches + REPEAT_ALERT_INCREMENT
    ):

        location_state["last_alert_inches"] = snow_inches

        return True

    return False


# ============================================================
# MAIN
# ============================================================

def main():

    print("========================================")
    print("Hunter Mountain Snow Alert Agent")
    print("========================================")

    state = load_state()

    forecasts = []

    # --------------------------------------------------------
    # Get forecasts for Base and Summit
    # --------------------------------------------------------

    for location_name, location in LOCATIONS.items():

        forecast = get_forecast(
            location_name,
            location,
        )

        forecasts.append(forecast)

        print(
            f"{location_name}: "
            f"{forecast['snowfall_inches']:.2f} "
            f"inches of forecast snow"
        )

    # --------------------------------------------------------
    # Hunter's official report is supplementary; failures do not stop forecasts.
    official_snow_report = get_hunter_official_snow_report()

    # TEST MODE
    # --------------------------------------------------------

    if TEST_MODE:

        print("TEST MODE enabled.")

        message = format_telegram_message(
            forecasts,
            "🧪 TEST REPORT",
            official_snow_report,
        )

        send_telegram_message(message)

        save_state(state)

        print("Test report sent.")

        return

    # --------------------------------------------------------
    # Check alerts for each location
    # --------------------------------------------------------

    alert_locations = []
    new_alert_locations = []

    for forecast in forecasts:

        location_name = forecast["location"]

        location_state = (
            state["locations"][location_name]
        )
        was_already_active = location_state.get("active_alert", False)

        if should_send_alert(
            forecast,
            location_state,
        ):
            alert_locations.append(location_name)
            if not was_already_active:
                new_alert_locations.append(location_name)

    # --------------------------------------------------------
    # Send alert if needed
    # --------------------------------------------------------

    if alert_locations:

        alert_type = (
            "🌨️ New snowfall forecast!"
            if new_alert_locations
            else "📈 Snowfall forecast updated!"
        )

        message = format_telegram_message(
            forecasts,
            alert_type,
            official_snow_report,
        )

        send_telegram_message(message)

        print(
            "Alert sent for: "
            + ", ".join(alert_locations)
        )

    else:

        print(
            "No new snowfall alert required."
        )

    # --------------------------------------------------------
    # Save updated state
    # --------------------------------------------------------

    save_state(state)

    print("State saved.")
    print("Agent finished successfully.")


if __name__ == "__main__":
    main()
