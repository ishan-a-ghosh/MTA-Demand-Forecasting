# Subway Pulse: MTA Demand Forecasting

*How predictable is New York City's subway traffic? I trained four models to forecast hourly ridership across 426 station complexes. On a historical test set, XGBoost reduced root mean squared error (RMSE) by 72% relative to linear regression.*

**[Explore Subway Pulse](https://subwaypulse.streamlit.app/)** · [Model results](#results) · [Run locally](#run-locally)

## Overview

Select a station on the map to see its projected ridership by hour, identify its busiest hour, or compare past predictions with recorded entries.

## Results

I evaluated all four models on **924,078 station-hours** with recorded ridership from July through September 2026. XGBoost had the lowest RMSE, at **139.56 riders per station-hour**. Its mean absolute error was **51.73 riders**.

![Test RMSE in riders per station-hour for OLS (502.81), Elastic Net (502.94), XGBoost (139.56), and the multilayer perceptron (145.05)](results/01_model_comparison.png)

One possible explanation for the gap between the linear and nonlinear models is how they handle rush hour. For instance, the linear models I specified assign the same 8 a.m. adjustment to every station. XGBoost and the neural network can learn a different morning rush hour pattern for each station. Both reduced RMSE by more than 70% relative to ordinary least squares (OLS), while Elastic Net performed about as well as OLS.

## Data

The MTA data cover hourly entries at each station complex from January 2023 through September 2026. A complex can include several connected stations.

| Input | Variables |
| --- | --- |
| Location | Station complex ID and borough |
| Calendar | Year, month, day of the week, hour and public holiday status |
| Weather | Temperature, precipitation, snowfall, relative humidity and wind speed |

## Data engineering

I wrote a [Python pipeline](etl_pipeline.py) to retrieve MTA records in weekly batches, sum ridership across fare and payment categories for each station-hour, and store the results in PostgreSQL. A separate lookup table stores station names, coordinates and boroughs. The pipeline saves its progress so an interrupted download can resume.

In the [training script](mta_demand_prediction.py), I matched each station-hour to weather observations by borough and timestamp and to holiday data by date. I dropped incomplete observations, standardized numerical variables and one-hot encoded categorical variables. The final XGBoost model used 481 transformed features.

## Methodology

I split the data chronologically.

| Sample | Period | Use |
| --- | --- | --- |
| Training | January 2023 – June 2025 | Fit candidate models |
| Validation | July 2025 – June 2026 | Select hyperparameters and training duration |
| Test | July – September 2026 | Evaluate final models |

Multiple linear regression served as the baseline for three other models.

- **Elastic Net.** The grid search covered 25 combinations of regularization strength and L1 ratio.
- **XGBoost.** I tested 25 randomly sampled combinations of tree depth and learning rate. Early stopping on the validation set selected 4,840 boosting rounds.
- **Multilayer perceptron (MLP).** The 27 configurations varied in architecture, learning rate and dropout. A Softplus output layer kept predictions nonnegative.

After selecting the hyperparameters, I fit the final models on the combined training and validation samples and evaluated them on the test set.

[View XGBoost training and validation curves](results/02_xgboost_convergence.png) · [View MLP curves](results/03_mlp_convergence.png)

## Feature Importance

I sampled roughly the same number of test hours per station and grouped SHAP values by original variable to measure the overall contribution of features such as station identity.

![Station complex and hour of day had the largest mean absolute grouped SHAP values for XGBoost, followed by borough and day of week.](results/04_xgboost_shap.png)

Station complex and hour of day contributed the most to XGBoost's predictions. Each weather variable contributed less, on average, than the day of the week. SHAP values reflect predictive importance and cannot be interpreted causally.

[View MLP feature importance](results/05_mlp_shap.png) · [View Elastic Net feature importance](results/06_elastic_net_shap.png)

## Dashboard and deployment

**Live forecast.** [GitHub Actions](.github/workflows/daily_forecast.yml) runs a daily job to generate hourly predictions for all 426 complexes covering today and the next two days. The pipeline checks for missing or duplicate station-hours and invalid values before publishing the forecast.

You can also select an individual station up to 15 days ahead. The app retrieves hourly weather forecasts from Open-Meteo using the station's coordinates and runs the saved XGBoost model. All times are local to New York.

**Historical performance.** Select a date from July through September 2026 to compare hourly predictions with recorded entries. Missing observations appear as gaps and are excluded from error calculations. The dashboard floors negative predictions at zero for display. Download the station CSV to see both raw and adjusted predictions.

## Applications

Hourly ridership forecasts could inform station staffing, resource allocation, and service scheduling across the MTA network.

## Limitations and next steps

The historical test used recorded weather, so the reported errors exclude weather forecast errors. The model can also predict entries during closures because it lacks data on service disruptions and special events. Estimating crowding on individual trains would require route, transfer and service frequency data.

### Next steps

- Compare XGBoost with each station's average ridership for the same hour and day of the week.
- Use archived weather forecasts to measure how accuracy varies by forecast horizon.

## Technology

| Task | Tools |
| --- | --- |
| Data collection and storage | Python, PostgreSQL, SQLAlchemy, pandas, Parquet |
| Modeling | scikit-learn, XGBoost, PyTorch, PyTorch Lightning |
| Interpretation and visualization | SHAP, Matplotlib, Plotly, PyDeck |
| Deployment | Streamlit, GitHub Actions |

## Repository guide

| File or directory | Purpose |
| --- | --- |
| [etl_pipeline.py](etl_pipeline.py) | Retrieve and aggregate MTA data in PostgreSQL |
| [mta_demand_prediction.py](mta_demand_prediction.py) | Train, tune and evaluate models and generate plots |
| [results/](results/) | Compare models, training curves and feature importance |
| [streamlit/app.py](streamlit/app.py) | Run the interactive dashboard |
| [streamlit/forecast.py](streamlit/forecast.py) | Retrieve weather and predict station ridership |
| [streamlit/daily_forecast.py](streamlit/daily_forecast.py) | Generate and validate network forecasts |
| [streamlit/build_data.py](streamlit/build_data.py) | Rebuild the dashboard's historical data from the original inputs and model files |

## Run locally

The repository includes the trained model, preprocessor and historical dashboard data. To run the app with Python 3.12 on macOS or Linux, use the following commands.

```bash
git clone https://github.com/ishan-a-ghosh/MTA-Demand-Forecasting.git
cd MTA-Demand-Forecasting
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r streamlit/requirements.txt
python -m streamlit run streamlit/app.py
```

Open [localhost:8501](http://localhost:8501). The map and on-demand weather requests require internet access. You can run the dashboard without an API key, a database or a GPU.

**Reproducing the training experiments** requires additional dependencies and the original `ridership.parquet`, `stations.parquet`, `weather.parquet` and `calendar.parquet` files. The repository includes only some of these inputs. To populate PostgreSQL, copy [`.env.example`](.env.example) to `.env`, set `DATABASE_URL` and run `etl_pipeline.py`. The training script assumes GPU access.

## Data sources

- MTA Subway Hourly Ridership via New York State Open Data, [2020–2024](https://data.ny.gov/d/wujg-7c2s) and [2025 onward](https://data.ny.gov/d/5wq4-mkjj)
- [Open-Meteo](https://open-meteo.com/) for live weather forecasts

## Author

**Ishan A. Ghosh** · Princeton University · Independent project, December 2026
