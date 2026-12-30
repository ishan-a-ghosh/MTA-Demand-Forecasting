"""Offline rebuild from original project and trusted checkpoints."""
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from resilience import run_job


def build(source, weights):
    sid='station_complex_id'
    ts='transit_timestamp'
    start=pd.Timestamp('2026-07-01')
    stations=pd.read_parquet(source/'stations.parquet')
    weather=pd.read_parquet(source/'weather.parquet',filters=[(ts,'>=',start)])
    calendar=pd.read_parquet(source/'calendar.parquet')
    actual=pd.read_parquet(source/'ridership.parquet',columns=[ts,sid,'ridership'],filters=[(ts,'>=',start)])
    pre=joblib.load(weights/'preprocessor.joblib')
    model=xgb.Booster(model_file=weights/'best_model.ubj')
    model.set_param({'device':'cpu','nthread':8})
    days=[]
    for month,w in weather.groupby(weather[ts].dt.month):
        d=stations.merge(w,on='borough')
        dt=d[ts].dt
        d=d.assign(year=dt.year,month=dt.month,hour=dt.hour,weekday=dt.dayofweek,date=dt.normalize()).merge(calendar,on='date').dropna()
        features=pre.transform(d[pre.feature_names_in_])
        assert features.shape[1]==model.num_features()
        d['prediction']=model.predict(xgb.DMatrix(features))
        print(month,len(d),flush=True)
        days.append(d[[ts,sid,'prediction']])
    data=pd.concat(days).merge(actual,on=[ts,sid],how='left',validate='1:1')
    data=data.sort_values([ts,sid])
    err=data.prediction-data.ridership
    print('RMSE',np.sqrt((err**2).mean()),'MAE',err.abs().mean(),'matched',err.count(),'missing',err.isna().sum())
    out=Path(__file__).parent
    data.to_parquet(out/'predictions.parquet',compression='zstd',index=False)
    stations.to_parquet(out/'stations.parquet',index=False)

if __name__=='__main__':
    run_job("history_build", lambda: build(Path(sys.argv[1]), Path(sys.argv[2])))
