# Greenhouse Monitor

An ESP32-connected environmental monitoring dashboard with a Flask backend, historical data storage, live weather context and machine-learning temperature warnings. The web interface is designed around the readings that matter most: current conditions, temperature and humidity trends, and recent sensor history.

## Overview

The ESP32 sends temperature, relative humidity and Wi-Fi signal strength to the Flask API over HTTPS. The backend validates and stores each reading, retrieves outside-weather context from Open-Meteo, and serves a responsive dashboard with two focused trend charts.

```text
ESP32
  │ HTTPS + API key
  ▼
Flask API (Render)
  ├── PostgreSQL / SQLite
  ├── Open-Meteo weather context (cached)
  ├── Linear regression: 15-minute temperature change
  ├── Logistic regression: overheat probability
  └── Dashboard · two trend charts · recent readings · CSV export
```

## Features

- Live temperature, humidity, dew-point and outside-weather KPIs.
- Temperature history with warning/critical reference levels and the model forecast.
- Humidity history with dew-point context.
- Status assessment based on configured thresholds, stale readings and the model's early-warning signal.
- Linear-regression temperature forecast and logistic-regression overheat probability.
- Recent-reading table and CSV export for the selected time range.
- API-key-protected ingestion endpoint and optional dashboard password.
- SQLite for local development; PostgreSQL recommended for hosted deployment.
- Responsive layout with light/dark appearance support.

## Repository Layout

| Path | Purpose |
|---|---|
| `firmware/level2_wifi/` | ESP32 firmware sketch for sensor readings, local indicators and HTTPS upload |
| `backend/app.py` | Flask routes, ingestion API, dashboard and chart endpoints |
| `backend/db.py` | Reading and weather data persistence |
| `backend/features.py` | Shared feature engineering for model training and inference |
| `backend/weather.py` | Open-Meteo client and cache |
| `backend/ml_service.py` | Loads trained models and produces predictions |
| `backend/charts.py` | Temperature and humidity chart generation |
| `backend/templates/` | Dashboard and model-insights pages |
| `backend/static/style.css` | Responsive dashboard styling |
| `ml/generate_synthetic_data.py` | Generates simulated training data |
| `ml/train_models.py` | Trains models and writes evaluation artifacts |
| `tools/send_fake_data.py` | Sends simulated ESP32 readings to the API |
| `tests/test_smoke.py` | API, dashboard and chart smoke tests |
| `render.yaml` | Render deployment blueprint |

## Requirements

- Python 3.11 or newer
- An ESP32 board and the sensor/display hardware supported by the firmware you configure
- A Wi-Fi network with 2.4 GHz support for the ESP32
- A PostgreSQL database for persistent hosted storage (recommended)

Install the Python dependencies:

```bash
python -m venv .venv

# Windows PowerShell
.venv\Scripts\Activate.ps1

# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

## Run Locally

1. Create a local environment file:

   ```bash
   # Windows PowerShell
   Copy-Item .env.example .env

   # macOS / Linux
   cp .env.example .env
   ```

2. Set a private `API_KEY` in `.env`. Leave `DATABASE_URL` empty to use local SQLite. Adjust the weather coordinates and timezone if needed.

3. Train the models and create the model evaluation artifacts:

   ```bash
   python ml/train_models.py
   ```

4. Start the Flask application:

   ```bash
   python -m backend.app
   ```

5. Open [http://127.0.0.1:5000](http://127.0.0.1:5000).

To populate the dashboard without an ESP32, open a second terminal and run:

```bash
python tools/send_fake_data.py --url http://127.0.0.1:5000 --key YOUR_API_KEY --hours 3 --failure
```

Outside weather requires an internet connection. If weather data is unavailable, the dashboard continues to operate using its fallback behavior.

## Deploy to Render

The included `render.yaml` defines the web service, build command, health-check route and environment variables.

1. Push the repository to GitHub.
2. In Render, choose **New → Blueprint** and select the repository.
3. Create a PostgreSQL database (Supabase or Render PostgreSQL can be used) and set its connection string as `DATABASE_URL` on the web service.
4. Confirm the generated `API_KEY` value in Render and copy it into the ESP32's private local configuration file. Never commit credentials.
5. Review `WEATHER_LAT`, `WEATHER_LON` and `DISPLAY_TZ` for the deployment location.
6. Deploy. The configured health endpoint is `/health`.

The service build installs dependencies and trains the models. The application start command is configured in `render.yaml`.

**Persistence note:** A hosted service with ephemeral storage should use PostgreSQL rather than a local SQLite file. Free hosting tiers may sleep when idle, so the first request after inactivity can take longer than usual.

## ESP32 Configuration

The firmware reads its settings from a local `config.h` file. Keep this file out of version control and configure the Wi-Fi credentials, server URL, API key, node ID and sensor selection to match your actual hardware and backend deployment. Install the Arduino libraries referenced by the firmware before compiling for the ESP32 Dev Module.

The firmware's local indicators are intended to continue operating independently of a successful cloud upload. Verify sensor type, pin assignments, alarm thresholds and electrical connections against your assembled hardware before deployment. Do not treat this prototype as a certified life-safety or fire-detection system.

## API

### `POST /api/ingest`

Accepts a JSON reading or a batch of readings. Include the API key in the `X-API-Key` header.

Example request body:

```json
{
  "node_id": "rack1",
  "temp": 24.5,
  "rh": 52.0,
  "rssi": -61
}
```

The API validates temperature, humidity and optional timestamps before saving the reading.

### Read-only Endpoints

| Endpoint | Description |
|---|---|
| `GET /health` | Application and model availability |
| `GET /api/latest` | Latest reading, status and prediction |
| `GET /api/readings?hours=6` | Historical readings for the selected period |
| `GET /api/export.csv?hours=24` | Download historical readings as CSV |
| `GET /` | Monitoring dashboard |
| `GET /model` | Model methodology and evaluation metrics |

## Machine-Learning Methodology

The project trains two models using simulated environmental time-series data:

- **Linear regression** estimates the change in temperature over the prediction horizon (15 minutes).
- **Logistic regression** estimates the probability that temperature will cross the configured warning threshold within that horizon.

Features include current temperature and humidity, dew point, recent temperature trends, outside weather and time-of-day information. Training uses a chronological train/validation/test split to avoid randomly mixing future observations into the past. The model page reports test-period metrics and selected diagnostic plots.

## Validation and Limitations

- The training dataset is synthetic. Its evaluation scores do not establish real-world accuracy; performance must be assessed again using representative readings from the deployed environment.
- Overheat events are relatively uncommon in the simulated test data, so precision and recall can vary with a small number of positive examples.
- The linear forecast can underreact to sudden temperature changes. The model output is an additional indication, not a replacement for threshold-based monitoring.
- Outside weather is obtained from a regional forecast service and is not a measurement from the sensor's exact location.
- The ingestion firmware currently uses `WiFiClientSecure::setInsecure()`, which skips TLS certificate verification. Use a trusted root CA for deployments requiring certificate validation.
- Hardware behavior, sensor calibration, live Render deployment and database-provider configuration must be verified in the target environment.
- This is an educational monitoring prototype, not a certified safety, fire-detection or environmental-control system.

## Tests

Run the smoke tests from the repository root:

```bash
python -m pytest -q
```

The end-to-end test uses simulated readings and a mocked weather response. It checks ingestion validation, prediction readiness, dashboard rendering, the two dashboard chart endpoints and CSV export. A live cloud deployment and physical hardware are outside the scope of these automated tests.

## License

This project is licensed under the MIT License.
See the [LICENSE](LICENSE) file for details.
