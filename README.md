# Green house Monitor: Wi-Fi + ML + Render dashboard

ESP32 posts temperature and humidity over HTTPS to a Flask app. The app stores the data, pulls outside
weather from Open-Meteo, runs **linear regression** (temperature change in the next 15 min) and
**logistic regression** (will the room pass 27 °C within 15 min?), and shows a dashboard with
**matplotlib charts** and a data table.

```
ESP32 --HTTPS POST--> Flask on Render --> Postgres (Supabase) / SQLite
                          |-- Open-Meteo (outside weather, cached 15 min)
                          |-- ML models (trained at build time)
                          +-- Dashboard: status, KPIs, 5 live charts, table, CSV, /model page
```

## What is in the folder
| Path | Purpose |
|---|---|
| `firmware/level2_wifi/` | ESP32 sketch (Wi-Fi, HTTPS upload, local alarm) + `config.example.h` |
| `backend/app.py` | Flask app: `/api/ingest`, `/api/latest`, `/api/readings`, `/api/export.csv`, dashboard, `/model` |
| `backend/features.py` | Feature definitions shared by training and serving |
| `backend/weather.py` | Open-Meteo client with cache |
| `backend/ml_service.py` | Loads models and predicts from the latest readings |
| `backend/charts.py` | Matplotlib charts (temperature, humidity, envelope, typical day, forecast) |
| `ml/generate_synthetic_data.py` | Simulated server-room data (120 days) |
| `ml/train_models.py` | Trains both models, writes metrics and charts |
| `tools/send_fake_data.py` | Fake ESP32, so you can test everything without hardware |
| `render.yaml` | Render Blueprint (build, start command, env vars) |

## 1. Run it on your laptop first
```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python ml/train_models.py                              # creates backend/models/ and the /model charts

cp .env.example .env                                   # Windows: copy .env.example .env
# edit .env and set API_KEY (it is loaded automatically). Or set it in the shell instead:
#   export API_KEY=change-me      (Windows PowerShell: $env:API_KEY="change-me")
python -m backend.app                                  # http://127.0.0.1:5000

# in a second terminal: fake 3 hours of data, with an AC failure at the end
python tools/send_fake_data.py --url http://127.0.0.1:5000 --key change-me --hours 3 --failure
```
Open http://127.0.0.1:5000. You should see the status badge, KPIs, charts, and the overheat risk rising.
(Outside weather needs internet access; without it the dashboard still works with a fallback value.)

## 2. Database for Render: use Postgres, not SQLite
Render's free web service has an **ephemeral disk** and goes to sleep when idle. A SQLite file would be wiped on
restarts and the model needs at least 5-15 minutes of history. So:
1. Create a free Postgres database (for example on Supabase, or Render's own Postgres; check the current free-tier limits and expiry).
2. Copy its **connection string** (`postgresql://user:password@host:5432/dbname`; Supabase may need `?sslmode=require` at the end).
3. You will paste it into Render as `DATABASE_URL`. Tables are created automatically on first start.

## 3. Deploy on Render
1. Push this folder to a **GitHub** repo (`.gitignore` already keeps secrets and generated files out).
2. Render dashboard: **New + > Blueprint**, pick the repo (it reads `render.yaml`). Or **New + > Web Service** and enter:
   - Build command: `pip install -r requirements.txt && python ml/train_models.py`
   - Start command: `gunicorn backend.app:app --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:$PORT`
3. Environment variables:
   - `API_KEY`: a long random string (the Blueprint generates one; copy it from Render for the firmware)
   - `DATABASE_URL`: your Postgres connection string
   - `WEATHER_LAT`, `WEATHER_LON`: **your location** (defaults are only an example)
   - `DISPLAY_TZ`: e.g. `Asia/Kolkata`
   - `DASHBOARD_PASSWORD`: optional, protects the dashboard with a login (user `admin`)
4. Deploy. The build trains the models (about a minute). Open `https://<your-app>.onrender.com/health`: it should
   return `{"ok": true, "model": true}`.
5. Test the live server with fake data:
   `python tools/send_fake_data.py --url https://<your-app>.onrender.com --key <API_KEY> --hours 2 --failure`

## 4. Connect the ESP32
1. Open `firmware/level2_wifi/`, copy `config.example.h` to `config.h`, and set Wi-Fi name/password, `SERVER_URL`, `API_KEY`, `NODE_ID`, and the sensor (`SENSOR_DHT22` or `SENSOR_SHT31`).
2. Install the libraries listed at the top of the `.ino` file. Board: ESP32 Dev Module.
3. Upload, open the Serial Monitor at 115200 baud. You should see `T=... RH=...` and `POST ... -> 200`.
4. Merge any Level 1 code you want to keep (your thresholds, OLED, calibration offsets). The local alarm in this sketch keeps working without Wi-Fi.

The first request after the Render service has been idle can take 30-60 s while it wakes up; the sketch uses a 25 s timeout and simply retries on the next cycle. Regular posting every 30 s keeps the service awake.

## 5. How the ML works (for your report and viva)
- **Features:** temperature, humidity, dew point, trend over the last 5 and 15 min, outside temperature and humidity, outside minus inside, time of day (sin/cos), weekend flag.
- **Linear regression:** predicts the change in temperature after 15 min (target = future minus current).
- **Logistic regression:** probability that the room crosses 27 °C within 15 min. Trained only on moments when the room is still below 27 °C, so it is a true early warning. `class_weight="balanced"` handles the rarity of failures; the alert threshold is chosen on a validation set.
- **Time-based split:** 70% train, 15% validation, 15% test, never shuffled.
- **Baselines** are reported on the `/model` page: "no change" and "keep trending" for the forecast, and a tuned rate-of-rise rule for the warning.
- The models are weighted sums, so the coefficients (see the coefficient chart) can later be exported to run on the ESP32.

## 6. Honest limitations (say these in your viva)
- **Training data is synthetic.** Metrics on it are optimistic (ROC-AUC near 1.0 is a sign the simulation is easy, not that the model is magic). Real data from your room will be harder. Log real data, export it with the CSV button, and retrain.
- **Few positive events in the test set** (tens of rows from a handful of simulated failures), so precision/recall are noisy.
- **The linear forecast underestimates fast ramps.** It learns mostly from normal air-conditioning cycles, where temperature turns around, so it shrinks steep trends. Its error during failures is about the same as the "no change" baseline. The logistic early warning is the more useful signal. A future step could be a model trained only on trend segments or extra features.
- Outside weather is a coarse regional value, not measured at your room.
- This is an early-warning aid, not a certified fire or safety system.
- The ESP32 sketch uses `setInsecure()` (no certificate check). Load the server root CA for production.

## 7. What I could and could not test
Tested here: model training, the Flask app with SQLite (ingest, validation, API key, predictions, all five charts, the pages, CSV export) using fake data and a mocked weather response.
**Not tested here:** the Postgres code path, the live Open-Meteo call (no internet in my environment), a real Render deploy, and the ESP32 sketch on actual hardware. If something fails on first run, send me the error text or the Serial Monitor output.

## 8. Troubleshooting
| Symptom | Likely cause |
|---|---|
| `POST ... -> 401` | `API_KEY` in `config.h` differs from Render |
| `POST ... -> -1` or timeout | Wi-Fi down, wrong `SERVER_URL`, or Render still waking up |
| Dashboard says "Waiting for data" | ESP32 not posting yet; try `send_fake_data.py` |
| "Collecting history" message | The model needs about 5 minutes of readings (15 for the full trend) |
| `/health` shows `"model": false` | Build did not run `python ml/train_models.py` |
| Charts empty or old | Auto-refresh every 30 s; charts are cached for 15 s |
| Data vanishes after restarts | You are using SQLite on Render; set `DATABASE_URL` to Postgres |
| DHT22 NaN | Wiring, missing pull-up (bare sensor), or reading faster than every 2 s |

## 9. Good next steps
Telegram/email alerts from the backend, door/leak/smoke sensors, an offline buffer on the ESP32, retraining from your own logged CSV, and Grafana if you want a second dashboard.
