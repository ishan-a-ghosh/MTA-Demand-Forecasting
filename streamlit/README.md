# Subway Pulse

Run from the project root with Python 3.12 so Streamlit loads the production privacy settings in `.streamlit/config.toml`. See [Error handling and recovery](ERROR_HANDLING.md) for the audit, fallback rules and tests.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r streamlit/requirements.txt
python -m streamlit run streamlit/app.py
```

Open http://localhost:8501 if it does not open automatically. The CARTO street layer needs internet access and the map uses WebGL. The searchable station selector works independently.

Select a date from July through September 2026. Zoom and click a circle or search by station name. The slider controls map volumes and highlights an hour in the chart. The station total always covers the entire day. Download a CSV with the original prediction, nonnegative forecast and available observations.

## Live forecast (default)
Select a station on the map or search by name. Choose today or one of the next 15 days in New York time. The included model runs locally on CPU. No API key or training run is needed. Station coordinates are sent to Open-Meteo (https://open-meteo.com/). Requests are cached per station for 30 minutes. Incomplete forecasts are rejected. Historical performance remains accessible when the weather service is unavailable.

Local calendar features and observed federal holidays match the original calendar. Forecast weather is station-specific while training used borough weather. Events and service changes are excluded. The forecast for today includes elapsed hours. CSV timestamps include the UTC offset. Raw predictions are retained alongside values floored at zero.

## Historical data
The included Parquet files cover 92 days, 426 complexes and 940,608 station-hours. The XGBoost model used 4,840 rounds and 481 transformed features. Its raw predictions reproduce RMSE 139.56 and MAE 51.73 on 924,078 observed station-hours. Missing observations are excluded. The full grid can include predictions during closures. Recorded weather makes this a retrospective test. The historical view runs independently of the weather API.

## Optional rebuild
Use the original project folder containing stations, weather, calendar and ridership Parquet files and a separate directory with best_model.ubj and preprocessor.joblib. Only load trusted joblib files. Use the original training environment if available. The scaler was saved with scikit-learn 1.7.2. This build was checked against the reported scores using scikit-learn 1.8 and XGBoost 3.5.

```sh
python -m pip install scikit-learn==1.7.2 joblib xgboost==3.5.0
python streamlit/build_data.py /path/to/MTA-Demand-Prediction /path/to/xgboost_checkpoints
```

Rebuilding replaces the two app data files. Restart Streamlit afterward. To deploy, put the SubwayPulse folder contents at your repository root, including .streamlit/config.toml, and select app.py as the Streamlit entry point. Keep the original .env and training artifacts private.
