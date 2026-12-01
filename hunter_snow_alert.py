
import os
import json
import requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# ============================================================
# CONFIGURATION
# ============================================================

TIMEZONE = ZoneInfo("America/New_York")

FORECAST_HOURS = 72

SNOW_ALERT_THRESHOLD_IN = 0.5
SNOW_UPDATE_THRESHOLD_IN = 0.75

STATE_FILE = "snow_state.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

# Hunter's published base/summit elevations.
# Coordinates are approximate forecast points.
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
# WEATHER DATA
# ============================================================

def get_forecast(location_name, location):
    print(f"Fetching {location_name} forecast...")

    url = "https://api.open-meteo.com/v1/forecast"

    params = {
        "latitude": location["latitude"],
        "longitude": location["longitude"],
        "elevation": location["elevation_m"],
        "hourly": (
            "snowfall,rain,temperature_2m,"
            "wind_speed_10m,wind_gusts_10m"
        ),
        "forecast_days": 4,
        "timezone": "America/New_York",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
    }

    response = requests.get(url, params=params, timeout=30)
    response.raise_for_status()

    return response.json()


def analyze_forecast(location_name, location, data):
    hourly = data["hourly"]

    now = datetime.now(TIMEZONE)
    end_time = now + timedelta(hours=FORECAST_HOURS)

    times = hourly["time"]
    snowfall = hourly["snowfall"]
    rain = hourly["rain"]
    temps = hourly["temperature_2m"]
    winds = hourly["wind_speed_10m"]
    gusts = hourly["wind_gusts_10m"]

    snow_hours = []
    forecast_hours = []

    for i, time_string in enumerate(times):
        forecast_time = datetime.fromisoformat(time_string)

        # Open-Meteo returns local time when timezone is specified.
        if forecast_time.tzinfo is None:
            forecast_time = forecast_time.replace(
                tzinfo=TIMEZONE
            )

        if now <= forecast_time < end_time:
            hour = {
                "time": forecast_time,
                "snow": snowfall[i] or 0,
                "rain": rain[i] or 0,
                "temp": temps[i],
                "wind": winds[i] or 0,
                "gust": gusts[i] or 0,
            }

            forecast_hours.append(hour)

            if hour["snow"] > 0:
                snow_hours.append(hour)

# API is configured for inches, so snowfall is already in inches.
snow_inches = sum(h["snow"] for h in forecast_hours)

    rain_inches = sum(h["rain"] for h in forecast_hours)

    avg_temp = (
        sum(h["temp"] for h in snow_hours) / len(snow_hours)
        if snow_hours
        else (
            sum(h["temp"] for h in forecast_hours)
            / len(forecast_hours)
            if forecast_hours else 0
        )
    )

    avg_wind = (
        sum(h["wind"] for h in forecast_hours)
        / len(forecast_hours)
        if forecast_hours else 0
    )

    max_gust = (
        max((h["gust"] for h in forecast_hours), default=0)
    )

    max_wind = (
        max((h["wind"] for h in forecast_hours), default=0)
    )

    quality = calculate_ski_quality(
        snow_inches,
        avg_temp,
        avg_wind,
        max_gust,
        rain_inches,
    )

    return {
        "name": location_name,
        "elevation_ft": location["elevation_ft"],
        "snow_inches": snow_inches,
        "rain_inches": rain_inches,
        "avg_snow_temp": avg_temp,
        "avg_wind": avg_wind,
        "max_wind": max_wind,
        "max_gust": max_gust,
        "quality": quality,
        "snow_hours": len(snow_hours),
    }


# ============================================================
# SKI QUALITY MODEL
# ============================================================

def calculate_ski_quality(
    snow_inches,
    temperature,
    avg_wind,
    max_gust,
    rain_inches,
):
    # Snowfall component: 0-5
    if snow_inches < 0.1:
        snow_score = 0
    elif snow_inches < 1:
        snow_score = 1
    elif snow_inches < 3:
        snow_score = 2
    elif snow_inches < 6:
        snow_score = 3
    elif snow_inches < 10:
        snow_score = 4
    else:
        snow_score = 5

    # Snow temperature component: 1-5
    # Colder temperatures help preserve dry/light snow.
    if 15 <= temperature <= 28:
        temp_score = 5
    elif 10 <= temperature <= 32:
        temp_score = 4
    elif 0 <= temperature <= 35:
        temp_score = 3
    elif temperature < 0:
        temp_score = 2
    else:
        temp_score = 1

    # Wind component: 1-5
    if avg_wind <= 8:
        wind_score = 5
    elif avg_wind <= 15:
        wind_score = 4
    elif avg_wind <= 25:
        wind_score = 3
    elif avg_wind <= 35:
        wind_score = 2
    else:
        wind_score = 1

    # Rain component: 1-5
    if rain_inches <= 0.01:
        rain_score = 5
    elif rain_inches <= 0.05:
        rain_score = 4
    elif rain_inches <= 0.20:
        rain_score = 3
    elif rain_inches <= 0.50:
        rain_score = 2
    else:
        rain_score = 1

    # Weighted overall score, converted to a 1-5 rating.
    weighted = (
        snow_score * 0.40
        + temp_score * 0.30
        + wind_score * 0.20
        + rain_score * 0.10
    )

    if snow_inches < 0.1:
    stars = 1
    else:
    stars = max(1, min(5, round(weighted)))

    # Powder potential is a separate indicator.
    powder = (
        snow_inches >= 1.0
        and temperature <= 25
        and avg_wind <= 15
        and rain_inches < 0.05
    )

    if stars == 5:
        description = "Excellent"
    elif stars == 4:
        description = "Very Good"
    elif stars == 3:
        description = "Good"
    elif stars == 2:
        description = "Fair"
    else:
        description = "Poor"

    return {
        "stars": stars,
        "description": description,
        "powder": powder,
        "snow_score": snow_score,
        "temp_score": temp_score,
        "wind_score": wind_score,
        "rain_score": rain_score,
    }


def stars_text(stars):
    return "★" * stars + "☆" * (5 - stars)


# ============================================================
# TELEGRAM
# ============================================================

def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "Telegram environment variables are missing."
        )

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    response = requests.post(
        url,
        data={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
        },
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
# MESSAGE FORMATTING
# ============================================================

def format_location_report(report):
    q = report["quality"]

    powder_text = (
        "❄️ Powder potential: YES"
        if q["powder"]
        else "Powder potential: Low / unlikely"
    )

    return (
        f"📍 {report['name']} "
        f"({report['elevation_ft']:,} ft)\n"
        f"❄️ New snowfall next 72h: "
        f"{report['snow_inches']:.2f} in\n"
        f"🌧 Rain: {report['rain_inches']:.2f} in\n"
        f"🌡 Temp during snow: "
        f"{report['avg_snow_temp']:.1f}°F\n"
        f"💨 Avg wind: {report['avg_wind']:.1f} mph\n"
        f"💨 Max gust: {report['max_gust']:.1f} mph\n"
        f"🎿 Ski quality: "
        f"{stars_text(q['stars'])} "
        f"({q['description']})\n"
        f"{powder_text}"
    )


def format_full_report(reports):
    now = datetime.now(TIMEZONE).strftime(
        "%a %b %d, %I:%M %p"
    )

    message = (
        f"🏔 HUNTER MOUNTAIN SNOW REPORT\n"
        f"Forecast updated: {now}\n"
        f"Window: Next {FORECAST_HOURS} hours\n\n"
    )

    for report in reports:
        message += (
            format_location_report(report)
            + "\n\n"
        )

    # Quick comparison
    base = next(r for r in reports if r["name"] == "Base")
    summit = next(
        r for r in reports if r["name"] == "Summit"
    )

    message += (
        "📊 ELEVATION COMPARISON\n"
        f"Base snowfall: {base['snow_inches']:.2f} in\n"
        f"Summit snowfall: {summit['snow_inches']:.2f} in\n"
        f"Summit advantage: "
        f"{summit['snow_inches'] - base['snow_inches']:+.2f} in\n"
    )

    best = max(reports, key=lambda r: r["quality"]["stars"])

    message += (
        f"\n🏆 Best forecast quality: {best['name']}"
    )

    return message


# ============================================================
# ALERT STATE
# ============================================================

def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "locations": {
                "Base": {
                    "active_alert": False,
                    "last_alert_inches": 0,
                },
                "Summit": {
                    "active_alert": False,
                    "last_alert_inches": 0,
                },
            }
        }

    with open(STATE_FILE, "r") as file:
        state = json.load(file)

    # Migrate older state files.
    if "locations" not in state:
        state = {
            "locations": {
                "Base": {
                    "active_alert": False,
                    "last_alert_inches": 0,
                },
                "Summit": {
                    "active_alert": False,
                    "last_alert_inches": 0,
                },
            }
        }

    for name in LOCATIONS:
        state["locations"].setdefault(
            name,
            {
                "active_alert": False,
                "last_alert_inches": 0,
            },
        )

    return state


def save_state(state):
    with open(STATE_FILE, "w") as file:
        json.dump(state, file, indent=2)


def check_snow_alerts(reports, state):
    alerts = []

    for report in reports:
        name = report["name"]
        snow = report["snow_inches"]

        location_state = state["locations"][name]

        if snow < SNOW_ALERT_THRESHOLD_IN:
            location_state["active_alert"] = False
            location_state["last_alert_inches"] = 0
            continue

        previous = location_state["last_alert_inches"]

        should_alert = (
            not location_state["active_alert"]
            or snow >= previous + SNOW_UPDATE_THRESHOLD_IN
        )

        if should_alert:
            alerts.append(report)

            location_state["active_alert"] = True
            location_state["last_alert_inches"] = snow

    return alerts


# ============================================================
# MAIN
# ============================================================

def main():
    print("Checking Hunter Mountain forecasts...")

    reports = []

    for name, location in LOCATIONS.items():
        data = get_forecast(name, location)

        report = analyze_forecast(
            name,
            location,
            data,
        )

        reports.append(report)

        print(
            f"{name}: {report['snow_inches']:.2f} in "
            f"forecast snowfall | "
            f"quality {report['quality']['stars']}/5"
        )

    # Print the full report to GitHub Actions logs.
    full_report = format_full_report(reports)

    print("\n" + full_report)

    state = load_state()

    # TEST_MODE can be temporarily enabled as a GitHub secret.
    test_mode = (
        os.getenv("TEST_MODE", "").lower() == "true"
    )

    alerts = check_snow_alerts(reports, state)

    if test_mode:
        send_telegram(
            "🧪 TEST MODE — Hunter Snow Alert\n\n"
            + full_report
        )

    elif alerts:
        message = (
            "🚨 HUNTER MOUNTAIN SNOW ALERT 🚨\n\n"
        )

        for report in alerts:
            message += (
                format_location_report(report)
                + "\n\n"
            )

        message += (
            "\nFull base/summit comparison:\n\n"
            + full_report
        )

        send_telegram(message)

    else:
        print(
            "No new snowfall alerts. "
            "Forecast checked successfully."
        )

    save_state(state)

    print("Forecast check complete.")


if __name__ == "__main__":
    main()
