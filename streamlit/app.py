from pathlib import Path
import pandas as pd
import streamlit as st
import plotly.graph_objects as go
import pydeck as pdk

st.set_page_config(page_title="Subway Pulse | NYC",page_icon="🚇",layout="wide")
root=Path(__file__).parent
sid="station_complex_id"
ts="transit_timestamp"
st.markdown("""<style>
.block-container{max-width:1540px;padding:2.6rem 3% 1.5rem}
header[data-testid=stHeader]{background:transparent;height:1rem}
[data-testid=stVerticalBlockBorderWrapper], [data-testid=stVerticalBlock][style*="border: 1px"]{background:white}
[data-testid=stMetricValue]{font-size:clamp(21px,2vw,34px);font-weight:650;letter-spacing:-.04em}
h1{letter-spacing:-.055em;font-size:2.3rem!important;padding:0!important}
.route{display:inline-grid;place-items:center;background:#0353c9;color:white;border-radius:50%;width:39px;height:39px;font-size:24px;margin-right:10px;vertical-align:5px}
.eyebrow{color:#536885;font-size:12px;font-weight:700;letter-spacing:1.5px}
</style>""",unsafe_allow_html=True)

@st.cache_data
def load_day(day):
    t=pd.Timestamp(day)
    d=pd.read_parquet(root/'predictions.parquet',filters=[(ts,">=",t),(ts,"<",t+pd.Timedelta(days=1))])
    d['forecast']=d.prediction.clip(lower=0)
    d['hour']=d[ts].dt.hour
    stations=pd.read_parquet(root/'stations.parquet').set_index(sid)
    return d,stations.join(d.groupby(sid).forecast.sum().rename('total'),how='inner').sort_values('station_complex')

def clicked():
    pts=st.session_state['network']['selection']['objects'].get('stops',[])
    if pts:
        st.session_state.station=int(pts[0][sid])

from datetime import datetime,timedelta
from forecast import NY, fetch, parse, predict, load_model
from requests import RequestException
from xgboost.core import XGBoostError

@st.cache_resource
def artifacts():
    return load_model()

@st.cache_data(ttl=1800,max_entries=128,show_spinner=False)
def weather(lat,lon,today):
    return fetch(lat,lon)

@st.cache_data(max_entries=6, show_spinner=False)
def network_day(day, version):
    start = pd.Timestamp(day, tz=NY)
    end = start + pd.DateOffset(days=1)
    frame = pd.read_parquet(
        root / "network_forecast.parquet",
        filters=[(ts, ">=", start), (ts, "<", end)],
    )
    if frame.empty:
        return None
    return frame.sort_values(ts)

import time

@st.fragment(run_every="60s")
def auto_refresh():
    now = datetime.now(NY)

    if "last_refresh" not in st.session_state:
        st.session_state.last_refresh = time.time()

    if "last_day" not in st.session_state:
        st.session_state.last_day = now.date()

    # Automatically roll over at midnight in New York
    if now.date() != st.session_state.last_day:
        st.session_state.last_day = now.date()
        st.session_state.last_refresh = time.time()
        st.session_state.future = now.date() + timedelta(days=1)
        st.rerun()

    # Refresh weather and predictions every 30 minutes
    if time.time() - st.session_state.last_refresh >= 1800:
        st.session_state.last_refresh = time.time()
        st.rerun()

head,dates=st.columns([2.6,1])
with head:
    st.markdown('<h1><span class="route">S</span>Subway Pulse</h1>',unsafe_allow_html=True)
    live=st.radio('View',['Live forecast','Historical performance'],horizontal=True,label_visibility='collapsed')=='Live forecast'
if live:
    auto_refresh()
with dates:
    if live:
        today=datetime.now(NY).date()
        date=st.date_input('Forecast date · New York',today+timedelta(days=1),min_value=today,max_value=today+timedelta(days=15),format='MM/DD/YYYY',key='future')
    else:
        date=st.date_input('Service date',pd.Timestamp('2026-09-16').date(),min_value=pd.Timestamp('2026-07-01').date(),max_value=pd.Timestamp('2026-09-30').date(),format="MM/DD/YYYY")
if date is None:
    st.stop()
network = None
fresh = False
if live:
    s=pd.read_parquet(root/'stations.parquet').set_index(sid).sort_values('station_complex')
    snapshot = root / "network_forecast.parquet"
    try:
        network = network_day(date, snapshot.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError):
        network = None
    if network is not None:
        hours = pd.date_range(date, date+timedelta(days=1), tz=NY, freq="h", inclusive="left")
        if (len(network) != len(s)*len(hours) or network.duplicated([sid,ts]).any()
                or not network[sid].isin(s.index).all() or not network[ts].isin(hours).all()):
            network = None
    if network is not None:
        s["total"] = network.groupby(sid).forecast.sum()
        fresh = st.toggle("Refresh selected station with live weather", key="fresh_weather",
                          help="The map keeps its daily totals. The station chart uses weather cached for up to 30 minutes.")
    else:
        st.caption("No saved network forecast for this date. Using on-demand station forecasts.")
else:
    d,s=load_day(date)
if st.session_state.get('station') not in s.index:
    st.session_state.station=611 if 611 in s.index else int(s.total.idxmax())
selected=st.session_state.station
if not live: a=d[d[sid]==selected].sort_values('hour')
row=s.loc[selected]
left,right=st.columns([1.13,1],gap='medium')
with left,st.container(border=True):
    st.markdown('<div class="eyebrow">NETWORK • '+date.strftime('%A, %B %d').upper()+'</div>',unsafe_allow_html=True)
    period='All day'
    if live:
        s['label'] = ('Select for forecast' if network is None else
                      s.total.map(lambda x: f'{x:,.0f} predicted riders'))
    else:
        period=st.select_slider('Map time (New York)',options=['All day']+[f'{h:02}:00' for h in range(24)])
        amounts=s.total if period=='All day' else d[d.hour==int(period[:2])].set_index(sid).forecast
        s['label']=amounts.map(lambda x:f'{x:,.0f} riders')
    s['color']=[[250,102,25,255] if i==selected else [0,82,201,185] for i in s.index]
    points=s.reset_index().sort_values(sid,key=lambda x:x==selected)
    layer=pdk.Layer('ScatterplotLayer',id='stops',data=points,get_position=['longitude','latitude'],
        get_radius=4,radius_units=pdk.types.String('pixels'),radius_min_pixels=4,radius_max_pixels=4,get_fill_color='color',pickable=True,auto_highlight=True,
        stroked=True,get_line_color=[255,255,255],line_width_min_pixels=1,line_width_max_pixels=1)
    deck=pdk.Deck(layers=[layer],map_style='light',map_provider='carto',
        initial_view_state=pdk.ViewState(latitude=40.728,longitude=-73.944,zoom=9.75),
        tooltip={'text':'{station_complex}\n{borough} · {label}'})
    st.pydeck_chart(deck,key='network',on_select=clicked,height=455)
    if live and network is not None:
        stamp = network.retrieved_at.max()
        st.caption(f"{s.total.sum():,.0f} predicted riders · {len(s)} complexes · Daily batch completed weather retrieval {stamp:%b %d, %H:%M %Z}. Hover for totals or click for hourly predictions.")
    elif live:
        st.caption('Click a station to predict its hourly ridership. The selected station is orange.')
    else:
        st.caption(f'{amounts.sum():,.0f} predicted riders · {len(s)} complexes · {period}  |  Hover for ridership. Click to select a station.')
with right,st.container(border=True):
    st.markdown('<div class="eyebrow">STATION • '+row.borough.upper()+'</div>',unsafe_allow_html=True)
    st.selectbox('Find a station',list(s.index),format_func=lambda i:s.at[i,'station_complex'],key='station',label_visibility='collapsed')
    if live:
        if network is not None and not fresh:
            a = network.loc[network[sid] == selected].copy().reset_index(drop=True)
            holiday = a.pop("holiday_name").iloc[0]
            updated = a.pop("retrieved_at").iloc[0]
        else:
            try:
                with st.spinner('Loading weather and predicting ridership…'):
                    data,updated=weather(row.latitude,row.longitude,today)
                    w=parse(data,date)
                    a,holiday=predict(w,selected,row.borough,artifacts())
            except (RequestException,ValueError,KeyError,TypeError,FileNotFoundError,XGBoostError) as error:
                st.error('Forecast unavailable. Check the connection and model files or try a closer date.')
                st.caption(str(error))
                if st.button('Retry forecast'):
                    weather.clear(row.latitude,row.longitude,today)
                    st.rerun()
                st.stop()
        st.caption(date.strftime('%A, %b %d') + (' · '+holiday if holiday else '') + ' · New York time')
    peak=a.loc[a.forecast.idxmax()]
    m1,m2,m3=st.columns(3)
    m1.metric('Daily prediction',f'{a.forecast.sum():,.0f}')
    m2.metric('Peak hour',peak[ts].strftime('%I %p').lstrip('0'))
    m3.metric('Peak riders',f'{peak.forecast:,.0f}')
    fig=go.Figure()
    fig.add_scatter(x=a.hour,y=a.forecast,name='Predicted',fill='tozeroy',fillcolor='rgba(0,86,212,.08)',line=dict(color='#0056d4',width=3))
    if not live: fig.add_scatter(x=a.hour,y=a.ridership,name='Observed',mode='lines+markers',marker_size=5,line=dict(color='#ea661d',width=2,dash='dot'))
    if period!='All day':
        fig.add_vline(x=int(period[:2]),line_color='#536885',line_dash='dash')
    fig.update_traces(hovertemplate='%{y:,.0f} riders<extra>%{fullData.name}</extra>')
    fig.update_layout(height=302,margin=dict(t=35,l=0,r=12,b=0),hovermode='x unified',
        paper_bgcolor='rgba(0,0,0,0)',plot_bgcolor='rgba(0,0,0,0)',font_color='#435572',
        legend=dict(orientation='h',y=1.18),xaxis=dict(tickvals=list(range(0,24,4)),ticktext=['12 am','4 am','8 am','Noon','4 pm','8 pm'],showgrid=False),
        yaxis=dict(rangemode='tozero',gridcolor='#e4eaf2',tickformat=',.0f'))
    if live:
        times=a[ts].dt.strftime('%H:%M %Z')
        fig.update_traces(x=list(range(len(a))),customdata=list(zip(times,a.temperature_2m,a.precipitation)),
            hovertemplate='%{customdata[0]} · %{y:,.0f} riders<br>%{customdata[1]:.1f} °C · %{customdata[2]:.1f} mm<extra></extra>')
        fig.update_layout(showlegend=False,hovermode='closest',height=252,
            xaxis=dict(tickvals=list(range(0,len(a),4)),ticktext=times.str[:5].tolist()[::4]))
    st.plotly_chart(fig,theme=None,config={'displayModeBar':False})
    if live:
        st.caption(f"Peak-hour weather · {peak.temperature_2m:.1f} °C · {peak.precipitation:.1f} mm precipitation · {peak.wind_speed_10m:.0f} km/h wind")
        source = "Daily batch" if network is not None and not fresh else "On demand"
        st.caption(f"{source} · [Open-Meteo](https://open-meteo.com/) · Retrieved {updated:%b %d, %H:%M %Z}")
    else:
        n=a.ridership.count()
        mae=(a.forecast-a.ridership).abs().mean()
        if n:
            st.caption(f'{a.ridership.sum():,.0f} observed riders across {n} of 24 hours · Mean absolute error of {mae:,.1f} riders per observed hour')
        else:
            st.caption('No recorded ridership for this date. Only model predictions are available.')
    st.download_button('Download station CSV',a.assign(station=row.station_complex).to_csv(index=False),f'station-{selected}-{date}.csv','text/csv')
if live:
    with st.expander('Hourly ridership and weather'):
        table=a[['forecast','temperature_2m','relative_humidity_2m','precipitation','snowfall','wind_speed_10m']].round(1)
        table.columns=['Riders','Temp (°C)','Humidity (%)','Precipitation (mm)','Snow (cm)','Wind (km/h)']
        table.insert(0,'Time',times)
        st.dataframe(table,hide_index=True)
with st.expander('About the model and data'):
    if live:
        st.write('XGBoost estimates hourly entries using station, borough, local calendar, U.S. federal holidays and station-coordinate weather forecasts. Daily forecasts cover the entire network. On-demand weather is cached for 30 minutes. Today includes estimates for elapsed hours. Daylight saving dates can contain 23 or 25 hours.')
        st.write('Training used borough weather through June 2026. These estimates use forecast weather and do not account for service disruptions, special events or new ridership trends. Historical accuracy may differ. Negative estimates are set to zero for display.')
    else:
        st.write('These are historical predictions for July–September 2026 using recorded weather, holiday status, station, borough and calendar features. The model was refit on data through June 2026. Times use the source’s New York clock.')
        st.write('Daily totals sum hourly predictions after flooring negative values at zero. Missing observations appear as gaps and are excluded from error calculations. The CSV includes both raw predictions and adjusted forecasts. Map time updates station tooltips and highlights the hour on the daily chart.')
