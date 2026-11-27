
import base64
import os
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

import streamlit as st
import folium
import folium.plugins
import folium.raster_layers
from streamlit_folium import st_folium

import pandas as pd
import numpy as np
import pydeck as pdk
import meteopy as mp
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import plotly.figure_factory as ff
from math import radians, isclose
from meteopy.RouteWeather.RouteWeather import (
    RouteWeatherError,
    attach_route_sample_etas,
    build_route_hourly_report,
    calculate_route_waypoint_times,
    cumulative_route_distances,
    fetch_openrouteservice_route,
    fetch_route_forecasts,
    route_forecast_days_needed,
    route_sun_daily,
    sample_route,
)
from meteopy.utils.browser_location import get_browser_location
from meteopy.utils.units import KM_PER_MILE, display_measurement, weather_for_display

st.set_page_config(layout='wide', page_title='Point Weather Forecasting')

debug = False
DEFAULT_MAP_CENTER = [33.76634, -118.16699]
DEFAULT_MAP_ZOOM = 12
SIDEBAR_GRAPHIC_PATH = Path(__file__).resolve(
).parent / 'assets' / 'weather-route-mark.svg'
WEATHER_ICON_DIR = Path(__file__).resolve().parent / 'assets' / 'weather'
FORECAST_PLOT_MARGIN_LEFT = 72
FORECAST_PLOT_MARGIN_RIGHT = 24
FORECAST_HEADER_HEIGHT = 118
LOCATION_MARKER_PANE = 'selected-location-marker'
TOOL_OPTIONS = {
    'point': 'Point Forecast',
    'route': 'Route Weather',
}
ROUTE_PATH_OPTIONS = {
    'Manual': None,
    'Driving': 'driving-car',
    'Walking': 'foot-walking',
    'Hiking': 'foot-hiking',
    'Cycling': 'cycling-regular',
}

HISTORICAL_VARIABLE_OPTIONS = {
    'Weather Code': 'weather_code',
    'Temperature Max': 'temperature_2m_max',
    'Temperature Min': 'temperature_2m_min',
    'Apparent Temperature Max': 'apparent_temperature_max',
    'Apparent Temperature Min': 'apparent_temperature_min',
    'Sunrise': 'sunrise',
    'Sunset': 'sunset',
    'Daylight Duration': 'daylight_duration',
    'Sunshine Duration': 'sunshine_duration',
    'UV Index Max': 'uv_index_max',
    'UV Index Clear Sky Max': 'uv_index_clear_sky_max',
    'Precipitation Sum': 'precipitation_sum',
    'Rain Sum': 'rain_sum',
    'Showers Sum': 'showers_sum',
    'Snowfall Sum': 'snowfall_sum',
    'Precipitation Hours': 'precipitation_hours',
    'Precipitation Probability Max': 'precipitation_probability_max',
    'Wind Speed Max': 'wind_speed_10m_max',
    'Wind Gusts Max': 'wind_gusts_10m_max',
    'Wind Direction Dominant': 'wind_direction_10m_dominant',
    'Shortwave Radiation Sum': 'shortwave_radiation_sum',
    'ET0 FAO Evapotranspiration': 'et0_fao_evapotranspiration',
}


# @st.cache_data
def fetch_forcast(latitude, longitude):
    api_url = mp.MeteoManager.forecast
    options = mp.OptionsForecast(latitude, longitude)
    hourly = mp.HourlyForcast().all()
    daily = mp.DailyForcast().all()
    manager = mp.MeteoManager(api_url, options, hourly, daily)
    r = manager.fetch()
    print("fetching...")
    return r


# @st.cache_data
def fetch_ensemble(latitude, longitude):
    api_url = mp.MeteoManager.ensemble
    options = mp.OptionsEnsemble(latitude, longitude)
    hourly = mp.HourlyEnsemble().all()
    manager = mp.MeteoManager(api_url, options, hourly)
    r = manager.fetch()
    print("fetching...")
    return r


def fetch_airquality(latitude, longitude):
    api_url = mp.MeteoManager.air_quality
    options = mp.OptionsAirQuality(latitude, longitude)
    hourly = mp.HourlyAirQuality().all()
    manager = mp.MeteoManager(api_url, options, hourly)
    r = manager.fetch()
    print("fetching...")
    return r


def fetch_historical(latitude, longitude, variables=None, years=40):
    today = pd.Timestamp.now('UTC').date()
    current_year = today.year
    start_date = f"{current_year - years + 1}-01-01"
    end_date = today.isoformat()

    if not variables:
        variables = ['temperature_2m_max']

    api_url = mp.MeteoManager.historical
    options = mp.OptionsHistorical(latitude, longitude, start_date, end_date)
    daily = mp.DailyHistorical()

    unsupported = [
        variable for variable in variables
        if not callable(getattr(daily, variable, None))
    ]
    if unsupported:
        raise ValueError(
            "Unsupported historical daily variable(s): "
            + ", ".join(unsupported)
        )

    for variable in variables:
        getattr(daily, variable)()

    manager = mp.MeteoManager(api_url, options, daily=daily)
    r = manager.fetch()
    print("fetching historical...")
    return r


@st.cache_data
def fetch_elevation(latitude, longitude):
    api_url = mp.MeteoManager.elevation
    options = mp.OptionsElevation(latitude, longitude)
    manager = mp.MeteoManager(api_url, options)
    r = manager.fetch()
    print("fetching elevation...")
    return r


@st.cache_data(ttl=300)
def fetch_rainviewer_frames():
    return mp.fetch_rainviewer_radar_frames()


def moving_average(data, window):
    return (
        pd.Series(data)
        .rolling(window=window, min_periods=1, center=True)
        .mean()
        .to_numpy()
    )


def route_precipitation_bins(route_hourly):
    precip_columns = ['rain', 'showers', 'snowfall']
    if route_hourly.empty or 'time' not in route_hourly.columns:
        return pd.DataFrame(columns=['time', *precip_columns])

    precip = route_hourly.copy()
    for column in precip_columns:
        if column not in precip.columns:
            precip[column] = 0.0

    precip = precip[['time', *precip_columns]].copy()
    precip['time'] = pd.to_datetime(precip['time'])
    precip = (
        precip
        .sort_values('time')
        .drop_duplicates('time', keep='last')
        .set_index('time')
    )
    bins = precip.resample(
        '1h', label='left', closed='left').mean().dropna(how='all')
    if bins.empty:
        return pd.DataFrame(columns=['time', *precip_columns])

    bins = bins.reset_index()
    bins['time'] = bins['time'] + pd.Timedelta(minutes=30)
    return bins


def daily_weather_symbol(weather_code, wind_speed=None, wind_gust=None, wind_unit='km/h'):
    try:
        code = int(round(float(weather_code)))
    except (TypeError, ValueError):
        code = None

    def numeric_or_zero(value):
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return 0.0
        return 0.0 if pd.isna(numeric) else numeric

    wind_thresholds = {
        'km/h': (40, 55),
        'mph': (25, 35),
        'm/s': (11, 15),
        'kn': (22, 30),
    }
    wind_limit, gust_limit = wind_thresholds.get(wind_unit, wind_thresholds['km/h'])
    is_windy = (
        numeric_or_zero(wind_speed) >= wind_limit
        or numeric_or_zero(wind_gust) >= gust_limit
    )

    if code in {95, 96, 99}:
        return 'storm', 'Thunderstorms'
    if code in {71, 73, 75, 77, 85, 86}:
        return 'snow', 'Snow'
    if code in {51, 53, 55, 56, 57}:
        return 'rain', 'Drizzle'
    if code in {61, 63, 65, 66, 67}:
        return 'rain', 'Rain'
    if code in {80, 81, 82}:
        return 'rain', 'Showers'
    if is_windy:
        return 'windy', 'Windy'
    if code in {45, 48}:
        return 'fog', 'Fog'
    if code == 0:
        return 'sunny', 'Sunny'
    if code in {1, 2}:
        return 'partly-cloudy', 'Partly cloudy'
    if code == 3:
        return 'cloudy', 'Cloudy'
    return 'cloudy', 'Conditions unavailable'


def daily_forecast_range(daily):
    if daily is None or daily.empty or 'time' not in daily.columns:
        return None
    days = pd.to_datetime(daily['time'], errors='coerce').dropna()
    if days.empty:
        return None
    return [days.min().normalize(), days.max().normalize() + pd.DateOffset(days=1)]


def weather_icon_data_uri(icon_name):
    icon_bytes = (WEATHER_ICON_DIR / f'{icon_name}.svg').read_bytes()
    encoded = base64.b64encode(icon_bytes).decode('ascii')
    return f'data:image/svg+xml;base64,{encoded}'


def daily_weather_card_image(date, icon_uri, description, high='', low=''):
    # Plotly gives the SVG a viewport as wide as one calendar day.
    description, high, low = escape(description), escape(high), escape(low)
    temperatures = f'{high} / {low}' if high and low else ''
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" font-family="system-ui, sans-serif"
        text-anchor="middle" fill="#334155">
        <title>{date:%a %m/%d} · {description} {temperatures}</title>
        <style>
            .compact {{ display: none; }}
            @media (max-width: 100px) {{
                .full {{ display: none; }}
                .compact {{ display: inline; font-size: 11px; }}
            }}
            @media (max-width: 38px) {{
                .compact {{ font-size: 9px; }}
            }}
            @media (max-width: 24px) {{
                .compact {{ font-size: 8px; }}
            }}
        </style>
        <rect width="100%" height="100%" fill="#f6f8fa" stroke="#cbd5e1"/>
        <image href="{icon_uri}" x="10%" y="29%" width="80%" height="36%"/>
        <g class="full">
            <text x="50%" y="19%" font-size="13" font-weight="650">{date:%a %m/%d}</text>
            <text x="50%" y="76%" font-size="11">{description}</text>
            <text x="50%" y="92%" font-size="11" fill="#526681">{temperatures}</text>
        </g>
        <g class="compact">
            <text x="50%" y="13%" font-weight="650">{date:%a}</text>
            <text x="50%" y="26%">{date:%m/%d}</text>
            <text x="50%" y="79%" fill="#526681">{high}</text>
            <text x="50%" y="92%" fill="#526681">{low}</text>
        </g>
    </svg>'''
    return 'data:image/svg+xml;base64,' + base64.b64encode(
        svg.encode('utf-8')).decode('ascii')


def add_daily_forecast_header(figure, forecast, unit_system='metric'):
    daily = forecast.get('daily')
    plot_range = daily_forecast_range(daily)
    if plot_range is None:
        return

    figure.update_xaxes(type='date', range=plot_range)
    layout = figure.layout
    plot_height = layout.height - layout.margin.t - layout.margin.b
    header_height = FORECAST_HEADER_HEIGHT / plot_height
    figure.update_layout(
        height=layout.height + FORECAST_HEADER_HEIGHT,
        margin_t=layout.margin.t + FORECAST_HEADER_HEIGHT,
    )

    daily_units = forecast.get('daily_units', {})
    temperature_unit = daily_units.get('temperature_2m_max') or '°C'
    low_unit = daily_units.get('temperature_2m_min') or temperature_unit
    wind_unit = daily_units.get(
        'windspeed_10m_max', daily_units.get('wind_speed_10m_max', 'km/h'))

    for _, day in daily.iterrows():
        date = pd.to_datetime(day.get('time'), errors='coerce')
        if pd.isna(date):
            continue
        start = date.normalize()

        weather_code = day.get('weathercode', day.get('weather_code'))
        wind_speed = day.get('windspeed_10m_max', day.get('wind_speed_10m_max'))
        wind_gust = day.get('windgusts_10m_max', day.get('wind_gusts_10m_max'))
        icon_name, description = daily_weather_symbol(
            weather_code, wind_speed, wind_gust, wind_unit)

        high = day.get('temperature_2m_max')
        low = day.get('temperature_2m_min')
        high_label = low_label = ''
        if not pd.isna(high) and not pd.isna(low):
            high, high_suffix = display_measurement(float(high), temperature_unit, unit_system)
            low, low_suffix = display_measurement(float(low), low_unit, unit_system)
            high_label = f'{high:.0f}{high_suffix}'
            low_label = f'{low:.0f}{low_suffix}'
        figure.add_layout_image(
            source=daily_weather_card_image(
                start, weather_icon_data_uri(icon_name), description,
                high_label, low_label,
            ),
            xref='x',
            x=start,
            xanchor='left',
            sizex=pd.Timedelta(days=1) // pd.Timedelta(milliseconds=1),
            yref='paper',
            y=1 + header_height,
            yanchor='top',
            sizey=header_height,
            sizing='stretch',
        )


def hover_value_with_unit(figure, trace):
    axis_id = trace.yaxis or 'y'
    unit = figure.layout['yaxis' + axis_id[1:]].ticksuffix
    return '%{y:.2~f}' + (f' {unit.strip()}' if unit else '')


def make_percentile_band(bounds):
    # Close a separate polygon for each run of available bounds.
    gaps = bounds.isna().any(axis=1)
    band_dates, band_values = [], []
    for _, segment in bounds.groupby(gaps.cumsum()):
        segment = segment.dropna()
        if len(segment) < 2:
            continue
        band_dates.extend([*segment.index, *segment.index[::-1], None])
        band_values.extend([*segment[0.90], *segment[0.10].iloc[::-1], None])
    if not band_dates:
        return None
    return go.Scatter(
        x=band_dates, y=band_values, mode='lines', name='P10–P90 band',
        line=dict(color='rgba(84, 120, 153, 0.66)', width=1),
        hoverinfo='skip', fill='toself', fillcolor='rgba(111, 146, 180, 0.30)',
        legendrank=1, zorder=0,
    )


def apply_value_box_hover(figure):
    hover_colors = {
        'Temperature': '#b91c1c',
        'Feels like': '#be4b9e',
        'Dewpoint': '#4d7c0f',
        'Humidity': '#1d4ed8',
        'Precip. %': '#0284c7',
        'Cloud Cover': '#64748b',
        'Pressure': '#1f2937',
        'Rain': '#0284c7',
        'Shower': '#0ea5e9',
        'Snow': '#64748b',
        'Wind Speed': '#2563eb',
        'Wind Gusts': '#ea580c',
        'PM2.5': '#991b1b',
        'PM10': '#c2410c',
        'AQI': '#7e22ce',
        'Ensemble mean': '#b91c1c',
        'Ensemble P10–P90': '#547899',
    }
    fallback_colors = [
        '#2563eb', '#64748b', '#0284c7',
        '#4d7c0f', '#ea580c', '#1f2937',
    ]

    figure.update_layout(
        hovermode='x',
        hoversubplots='axis',
        hoverdistance=60,
        spikedistance=-1,
        hoverlabel=dict(
            # Hide Plotly's duplicate x-axis hover callout. Each visible
            # value badge supplies its own colors below.
            bgcolor='rgba(0,0,0,0)',
            bordercolor='rgba(0,0,0,0)',
            font=dict(color='rgba(0,0,0,0)', size=11),
            namelength=0,
            showarrow=False,
        ),
    )
    figure.update_xaxes(
        showspikes=True,
        spikecolor='#64748b',
        spikedash='dot',
        spikethickness=1,
        spikesnap='cursor',
        spikemode='across',
    )

    for index, trace in enumerate(figure.data):
        if trace.hoverinfo == 'skip' or trace.meta == 'forecast-hover-time':
            continue
        color = hover_colors.get(
            trace.name, fallback_colors[index % len(fallback_colors)])
        trace.update(
            hovertemplate=(
                trace.hovertemplate or hover_value_with_unit(figure, trace) + '<extra></extra>'
            ),
            hoverlabel=dict(
                bgcolor=color,
                bordercolor=color,
                font=dict(color='white', size=11),
                namelength=0,
                showarrow=True,
            ),
        )
    return figure


def add_hover_time_label(figure, times, values):
    if any(
        getattr(trace, 'meta', None) == 'forecast-hover-time'
        for trace in figure.data
    ):
        return figure

    numeric_values = pd.to_numeric(
        pd.Series(values), errors='coerce').dropna()
    if numeric_values.empty:
        return figure

    minimum = numeric_values.min()
    maximum = numeric_values.max()
    padding = max((maximum - minimum) * 0.03, 0.5)
    hover_y = maximum + padding
    times = list(times)
    figure.add_trace(
        go.Scatter(
            x=times,
            y=[hover_y] * len(times),
            mode='markers',
            marker=dict(size=1, color='rgba(15,23,42,0.01)'),
            meta='forecast-hover-time',
            name='Hover time',
            showlegend=False,
            cliponaxis=False,
            hovertemplate=(
                '<b>%{x|%-I%p}</b><br>'
                '%{x|%a %m/%d}'
                '<extra></extra>'
            ),
            hoverlabel=dict(
                bgcolor='rgba(255,255,255,0.96)',
                bordercolor='rgba(255,255,255,0)',
                font=dict(color='#0f172a', size=10),
                showarrow=False,
            ),
        ),
        row=1,
        col=1,
    )
    return figure


def configure_forecast_hover(figure, hourly, temperature_columns):
    apply_value_box_hover(figure)
    available_columns = [
        column for column in temperature_columns if column in hourly.columns]
    if available_columns:
        temperature_values = pd.concat(
            [hourly[column] for column in available_columns],
            ignore_index=True,
        )
        add_hover_time_label(
            figure, hourly['time'], temperature_values)
    return figure


def make_forecast_plot(df, aq=None, unit_system='metric'):
    # Subplots (forecast)

    df_hourly, hourly_units = weather_for_display(
        df['hourly'], df.get('hourly_units', {}), unit_system)
    df_daily = df.get('daily', pd.DataFrame())
    freezing, _ = display_measurement(0, '°C', unit_system)
    snow_depth = df_hourly['snowfall'] * (10 if hourly_units['snowfall'] == 'cm' else 1)

    f_fig = make_subplots(
        rows=6,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.02,
        specs=[[{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               ],
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=df_hourly['temperature_2m'], name='Temperature', line=dict(color='firebrick'), opacity=1, legendgroup='1',
        ),
        secondary_y=False, row=1, col=1,
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=df_hourly['apparent_temperature'], name='Feels like', line=dict(color='firebrick'), opacity=0.4, legendgroup='1',
        ),
        secondary_y=False, row=1, col=1,
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=df_hourly['dew_point_2m'], name='Dewpoint', line=dict(color='forestgreen'), opacity=0.4, legendgroup='1',
        ),
        secondary_y=False, row=1, col=1,
    )

    f_fig.add_hline(
        y=freezing, row=1, col=1, opacity=0.5, line=dict(color='rgb(0,0,255)')
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=df_hourly['relative_humidity_2m'], name='Humidity', line=dict(color='darkblue'), opacity=0.4, legendgroup='1',
        ),
        secondary_y=False, row=2, col=1,
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=df_hourly['precipitation_probability'], name='Precip. %', fill='tozeroy', line_color='rgba(165,210,225,0.8)', fillcolor='rgba(165,210,225,0.8)', legendgroup='2',
        ),
        secondary_y=False, row=3, col=1,
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=moving_average(df_hourly['cloud_cover'], 3), fill='tozeroy', line_color='rgba(0,0,0,0.1)', fillcolor='rgba(0,0,0,0.1)', name='Cloud Cover', legendgroup='2',
        ),
        secondary_y=False, row=3, col=1,
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=moving_average(df_hourly['surface_pressure'], 3), name='Pressure', legendgroup='2', line=dict(color='rgba(0,0,0,0.95)')
        ),
        secondary_y=True, row=3, col=1,
    )

    f_fig.add_trace(
        go.Bar(
            x=df_hourly['time'], y=df_hourly['rain'], name='Rain', legendgroup='3',
        ),
        secondary_y=False, row=4, col=1,
    )

    f_fig.add_trace(
        go.Bar(
            x=df_hourly['time'], y=df_hourly['showers'], name='Shower', legendgroup='3',
        ),
        secondary_y=False, row=4, col=1,
    )

    f_fig.add_trace(
        go.Bar(
            x=df_hourly['time'], y=snow_depth, name='Snow', legendgroup='3',
        ),
        secondary_y=False, row=4, col=1,
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=moving_average(df_hourly['wind_speed_10m'], 3), name='Wind Speed', legendgroup='4',
        ),
        secondary_y=False, row=5, col=1,
    )

    f_fig.add_trace(
        go.Scatter(
            x=df_hourly['time'], y=moving_average(df_hourly['wind_gusts_10m'], 3), name='Wind Gusts', legendgroup='4',
        ),
        secondary_y=False, row=5, col=1,
    )

    if aq is not None and 'hourly' in aq:
        aq_hourly = aq['hourly']
        if 'pm2_5' in aq_hourly.columns:
            f_fig.add_trace(
                go.Scatter(
                    x=aq_hourly['time'], y=aq_hourly['pm2_5'], name='PM2.5', line=dict(color='maroon'), legendgroup='5',
                ),
                secondary_y=False, row=6, col=1,
            )
        if 'pm10' in aq_hourly.columns:
            f_fig.add_trace(
                go.Scatter(
                    x=aq_hourly['time'], y=aq_hourly['pm10'], name='PM10', line=dict(color='darkorange'), legendgroup='5',
                ),
                secondary_y=False, row=6, col=1,
            )
        elif 'european_aqi' in aq_hourly.columns:
            f_fig.add_trace(
                go.Scatter(
                    x=aq_hourly['time'], y=aq_hourly['european_aqi'], name='AQI', line=dict(color='purple'), legendgroup='5',
                ),
                secondary_y=False, row=6, col=1,
            )

    current_time = df.get('current', {}).get('time')
    if current_time is not None:
        f_fig.add_vline(
            x=current_time, row='all', col=1, opacity=0.5, line=dict(color='rgb(100,100,100)')
        )

    if not df_daily.empty and {'time', 'sunrise', 'sunset'}.issubset(df_daily.columns):
        for i, row in df_daily.iterrows():
            f_fig.add_vline(
                x=row["time"], row='all', col=1, opacity=0.05, line=dict(color='rgb(100,100,100)')
            )
            if i == 0:
                ss = row['sunset']
            else:
                sr = row['sunrise']
                f_fig.add_vrect(
                    x0=ss,
                    x1=sr,
                    fillcolor="rgb(100,100,100)",
                    opacity=0.05,
                    line_width=0,
                )
                ss = row['sunset']

    layout = {
        'legend_tracegroupgap': 90,
        'height': 1300,
        'barmode': 'stack',
        'margin': dict(
            l=FORECAST_PLOT_MARGIN_LEFT,
            r=FORECAST_PLOT_MARGIN_RIGHT,
            t=16,
            b=40,
        ),
        'xaxis': {
            'anchor': 'y',
            'matches': 'x2',
            'showticklabels': True,
        },
        'xaxis2': {
            'anchor': 'y3',
            'showticklabels': True,
        },
        'xaxis3': {
            'anchor': 'y5',
            'showticklabels': True,
        },
        'xaxis4': {
            'anchor': 'y7',
            'showticklabels': True,
        },
        'xaxis5': {
            'anchor': 'y9',
            'showticklabels': True,
        },
        'xaxis6': {
            'anchor': 'y11',
            'showticklabels': True,
        },
        'yaxis': {
            'anchor': 'x',
            'ticksuffix': hourly_units.get('temperature_2m', ''),
            'title': 'Temperature',
        },
        'yaxis3': {
            'anchor': 'x2',
            'range': [0, 100],
            'ticksuffix': hourly_units.get('relative_humidity_2m', ''),
            'title': 'Relative Humidy %',
        },
        'yaxis5': {
            'anchor': 'x3',
            'range': [0, 100],
            'ticksuffix': hourly_units.get('precipitation_probability', ''),
            'title': 'Precipitation &</br></br> Cloud Cover %',
        },
        'yaxis6': {
            'anchor': 'x3',
            'rangemode': 'nonnegative',
            'showgrid': False,
            'showticklabels': False,
            'ticksuffix': hourly_units['surface_pressure'],
        },
        'yaxis7': {
            'anchor': 'x4',
            'ticksuffix': hourly_units.get('precipitation', hourly_units.get('rain', '')),
            'rangemode': 'nonnegative',
            'title': 'Precipitation',
        },
        'yaxis8': {
            'anchor': 'x4',
            'side': 'right',
            'showgrid': False,
            'showticklabels': False,
        },
        'yaxis9': {
            'anchor': 'x5',
            'ticksuffix': hourly_units.get('wind_speed_10m', ''),
            'rangemode': 'nonnegative',
            'title': 'Wind Speed',
        },
        'yaxis10': {
            'anchor': 'x5',
            'side': 'right',
            'showgrid': False,
            'showticklabels': False,
        },
        'yaxis11': {
            'anchor': 'x6',
            'rangemode': 'nonnegative',
            'title': 'Air Quality',
        },
        'legend': dict(
            orientation="h",
            groupclick='toggleitem',
        ),
    }
    f_fig.update_layout(**layout)
    configure_forecast_hover(
        f_fig,
        df_hourly,
        ['temperature_2m', 'apparent_temperature', 'dew_point_2m'],
    )
    add_daily_forecast_header(f_fig, df, unit_system)
    return f_fig


def make_ensemble_plot(de, df, unit_system='metric'):
    # Subplots (ensemble)

    de_hourly, hourly_units = weather_for_display(
        de['hourly'], de.get('hourly_units', {}), unit_system)
    df_daily = df['daily']
    freezing, _ = display_measurement(0, '°C', unit_system)

    e_fig = make_subplots(
        rows=6,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.02,
        specs=[[{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               [{'secondary_y': True}],
               ],
    )

    hourly = de_hourly.set_index('time')
    variables = (
        'apparent_temperature', 'cloud_cover', 'precipitation',
        'wind_speed_10m', 'wind_gusts_10m', 'pressure_msl',
    )
    legend_groups = set()
    temperature_columns = []
    for row, variable in enumerate(variables, start=1):
        columns = [
            column for column in hourly
            if column.partition('_member')[0] == variable
        ]
        members = hourly[columns].apply(
            pd.to_numeric, errors='coerce').dropna(axis=1, how='all')
        if members.empty:
            continue
        if row == 1:
            temperature_columns = list(members.columns)

        for _, values in members.items():
            e_fig.add_trace(
                go.Scatter(
                    x=values.index, y=values, mode='lines',
                    name='Ensemble members', hoverinfo='skip',
                    legendgroup='ensemble_members', legendrank=0, zorder=-1,
                    showlegend='ensemble_members' not in legend_groups,
                    line=dict(color='lightgray', width=1), opacity=0.24,
                ),
                row=row, col=1,
            )
            legend_groups.add('ensemble_members')

        unit = (hourly_units.get(variable) or '').strip()
        suffix = f' {unit}' if unit else ''
        bounds = members.quantile([0.10, 0.90], axis=1).T
        band = make_percentile_band(bounds)
        if band is not None:
            band.update(
                legendgroup='ensemble_band',
                showlegend='ensemble_band' not in legend_groups,
            )
            e_fig.add_trace(band, row=row, col=1)
            legend_groups.add('ensemble_band')
            e_fig.add_trace(
                go.Scatter(
                    x=hourly.index, y=bounds[0.90], mode='lines',
                    name='Ensemble P10–P90', line=dict(width=0),
                    legendgroup='ensemble_band', showlegend=False,
                    customdata=np.column_stack((bounds[0.10], members.count(axis=1))),
                    hovertemplate=(
                        f'P10 %{{customdata[0]:.2~f}}{suffix}<br>'
                        f'P90 %{{y:.2~f}}{suffix}<br>'
                        'Members %{customdata[1]:.0f}<extra></extra>'
                    ),
                ),
                row=row, col=1,
            )
        e_fig.add_trace(
            go.Scatter(
                x=hourly.index, y=members.mean(axis=1), mode='lines',
                name='Ensemble mean', legendgroup='ensemble_mean', legendrank=2,
                showlegend='ensemble_mean' not in legend_groups, zorder=2,
                line=dict(color='firebrick', width=2.5),
                hovertemplate=f'Mean %{{y:.2~f}}{suffix}<extra></extra>',
            ),
            row=row, col=1,
        )
        legend_groups.add('ensemble_mean')

    e_fig.add_hline(
        y=freezing, row=1, col=1, opacity=0.5, line=dict(color='rgb(0,0,255)')
    )

    e_fig.add_vline(
        x=df['current']['time'], row='all', col=1, opacity=0.5, line=dict(color='rgb(100,100,100)')
    )

    for i, row in df_daily.iterrows():
        e_fig.add_vline(
            x=row["time"], row='all', col=1, opacity=0.05, line=dict(color='rgb(100,100,100)')
        )
        if i == 0:
            ss = row['sunset']
        else:
            sr = row['sunrise']
            e_fig.add_vrect(
                x0=ss,
                x1=sr,
                fillcolor="rgb(100,100,100)",
                opacity=0.05,
                line_width=0,
            )
            ss = row['sunset']

    layout = {
        'height': 1300,
        'margin': dict(
            l=FORECAST_PLOT_MARGIN_LEFT,
            r=FORECAST_PLOT_MARGIN_RIGHT,
            t=16,
            b=40,
        ),
        'xaxis': {
            'anchor': 'y',
            'matches': 'x2',
            'showticklabels': False,
        },
        'xaxis2': {
            'anchor': 'y3',
            'showticklabels': False,
        },
        'xaxis3': {
            'anchor': 'y5',
            'showticklabels': False,
        },
        'xaxis4': {
            'anchor': 'y7',
            'showticklabels': False,
        },
        'xaxis5': {
            'anchor': 'y9',
            'showticklabels': False,
        },
        'xaxis6': {
            'anchor': 'y11',
            'showticklabels': True,
        },
        'yaxis': {
            'anchor': 'x',
            'ticksuffix': hourly_units['apparent_temperature'],
            'title': 'Feels Like',
        },
        'yaxis2': {
            'anchor': 'x',
            'side': 'right',
            'showgrid': False,
            'showticklabels': False,
        },
        'yaxis3': {
            'anchor': 'x2',
            'range': [0, 100],
            'ticksuffix': hourly_units['cloud_cover'],
            'title': 'Cloud Cover',
        },
        'yaxis4': {
            'anchor': 'x2',
            'side': 'right',
            'showgrid': False,
            'showticklabels': False,
        },
        'yaxis5': {
            'anchor': 'x3',
            'ticksuffix': hourly_units['precipitation'],
            'rangemode': 'nonnegative',
            'title': 'Precipitation',
        },
        'yaxis6': {
            'anchor': 'x3',
            'side': 'right',
            'showgrid': False,
            'showticklabels': False,
        },
        'yaxis7': {
            'anchor': 'x4',
            'ticksuffix': hourly_units['wind_speed_10m'],
            'rangemode': 'nonnegative',
            'title': 'Wind Speed',
        },
        'yaxis8': {
            'anchor': 'x4',
            'side': 'right',
            'showgrid': False,
            'showticklabels': False,
        },
        'yaxis9': {
            'anchor': 'x5',
            'ticksuffix': hourly_units['wind_gusts_10m'],
            'rangemode': 'nonnegative',
            'title': 'Wind Gusts',
        },
        'yaxis10': {
            'anchor': 'x5',
            'side': 'right',
            'showgrid': False,
            'showticklabels': False,
        },
        'yaxis11': {
            'anchor': 'x6',
            'ticksuffix': hourly_units['pressure_msl'],
            'rangemode': 'nonnegative',
            'title': 'Pressure',
        },
        'legend': dict(
            orientation="h",
            groupclick='togglegroup',
        ),
    }
    e_fig.update_layout(**layout)
    configure_forecast_hover(
        e_fig,
        de_hourly,
        temperature_columns,
    )
    add_daily_forecast_header(e_fig, df, unit_system)
    return e_fig


def make_historical_plot(historical, variables, start_month=1, unit_system='metric'):
    daily, daily_units = weather_for_display(
        historical['daily'], historical.get('daily_units', {}), unit_system)
    missing_variables = [
        variable for variable in variables
        if variable not in daily.columns
    ]
    if missing_variables:
        raise ValueError(
            "Historical data is missing selected variable(s): "
            + ", ".join(missing_variables)
            + ". Fetch historical weather again for the selected outputs."
        )

    daily['time'] = pd.to_datetime(daily['time'])
    daily['season'] = daily['time'].apply(
        lambda t: t.year if t.month >= start_month else t.year - 1)

    # Keep February 29 distinct even when February is in the next calendar year.
    base_year = 2000 if start_month <= 2 else 1999

    def season_plot_time(t):
        return t.replace(year=base_year + int(t.month < start_month))

    daily['plot_time'] = daily['time'].apply(season_plot_time)

    now = pd.Timestamp.now('UTC')
    current_season = now.year if now.month >= start_month else now.year - 1
    seasons = sorted(daily['season'].unique())
    historical_dates = daily.loc[daily['season'] != current_season, 'time'].dropna()
    historical_label = 'Historical'
    if not historical_dates.empty:
        first_year, last_year = historical_dates.min().year, historical_dates.max().year
        year_range = str(first_year) if first_year == last_year else f'{first_year}–{last_year}'
        historical_label = f'Historical {year_range}'
    row_count = max(1, len(variables))

    h_fig = make_subplots(
        rows=row_count,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.05,
    )

    legend_groups = set()
    for row, variable in enumerate(variables, start=1):
        historical_values = []
        average_values = variable not in {
            'weather_code', 'wind_direction_10m_dominant', 'sunrise', 'sunset',
        }
        for season in seasons:
            year_data = daily[daily['season'] == season].sort_values('time')
            if year_data.empty:
                continue

            year_data = year_data.copy()
            if 'sum' in variable:
                year_data[variable] = year_data[variable].cumsum()

            season_label = f"{season}-{season + 1}" if start_month != 1 else str(
                season)
            is_current = season == current_season
            legend_group = 'current' if is_current else 'historical'
            if not is_current and average_values:
                values = pd.to_numeric(year_data[variable], errors='coerce')
                historical_values.append(
                    pd.Series(values.to_numpy(), index=year_data['plot_time']))
            h_fig.add_trace(
                go.Scatter(
                    x=year_data['plot_time'],
                    y=year_data[variable],
                    mode='lines',
                    name=f'Current {season_label}' if is_current else historical_label,
                    meta=season_label,
                    legendgroup=legend_group,
                    showlegend=legend_group not in legend_groups,
                    legendrank=2 if is_current else 0,
                    zorder=2 if is_current else -1,
                    line=dict(
                        color='firebrick' if is_current else 'lightgray', width=3 if is_current else 1),
                    opacity=1.0 if is_current else 0.24,
                ),
                row=row,
                col=1,
            )
            legend_groups.add(legend_group)

        if historical_values:
            by_date = pd.concat(historical_values).groupby(level=0)
            mean = by_date.mean()
            if mean.notna().any():
                dates = pd.date_range(mean.index.min(), mean.index.max())
                bounds = by_date.quantile([0.10, 0.90]).unstack().reindex(dates)
                seasons_per_date = by_date.count().reindex(dates, fill_value=0)
                unit = daily_units.get(variable) or ''
                suffix = f' {unit.strip()}' if unit else ''

                band = make_percentile_band(bounds)
                if band is not None:
                    band.update(
                        legendgroup='historical_band',
                        showlegend='historical_band' not in legend_groups,
                    )
                    h_fig.add_trace(band, row=row, col=1)
                    legend_groups.add('historical_band')
                h_fig.add_trace(
                    go.Scatter(
                        x=dates, y=bounds[0.90], mode='lines',
                        name='Historical P10–P90', line=dict(width=0),
                        legendgroup='historical_band', showlegend=False, zorder=0,
                        customdata=np.column_stack((bounds[0.10], seasons_per_date)),
                        hovertemplate=(
                            '%{x|%b %d}<br>'
                            f'P10 %{{customdata[0]:.2~f}}{suffix}<br>'
                            f'P90 %{{y:.2~f}}{suffix}<br>'
                            'Seasons %{customdata[1]:.0f}'
                            '<extra>Historical range</extra>'
                        ),
                    ),
                    row=row,
                    col=1,
                )
                h_fig.add_trace(
                    go.Scatter(
                        x=mean.index, y=mean, mode='lines',
                        name='Historical mean', meta='Historical mean',
                        legendgroup='historical', showlegend=False, zorder=1,
                        line=dict(color='#9a9a9a', width=2),
                    ),
                    row=row, col=1,
                )

    x_start = pd.Timestamp(f"{base_year}-{start_month:02d}-01")
    x_end = x_start + pd.DateOffset(years=1) - pd.Timedelta(days=1)

    layout = {
        'hovermode': 'x',
        'hoverlabel': dict(bgcolor='rgba(255,255,255,0.5)'),
        'height': 400 + 250 * row_count,
        'xaxis': {
            'title': 'Day of Year',
            'range': [x_start, x_end],
            'tickformat': '%b %d',
            'showgrid': True,
        },
        'yaxis': {
            'title': variables[0].replace('_', ' ').title(),
            'ticksuffix': daily_units.get(variables[0], ''),
        },
        'legend': dict(orientation='h', groupclick='togglegroup'),
    }

    for row in range(2, row_count + 1):
        layout[f'yaxis{row}'] = {
            'title': variables[row - 1].replace('_', ' ').title(),
            'ticksuffix': daily_units.get(variables[row - 1], ''),
        }

    h_fig.update_layout(**layout)
    for trace in h_fig.data:
        if trace.hoverinfo == 'skip' or trace.hovertemplate is not None:
            continue
        trace.hovertemplate = (
            '%{x}<br>' + hover_value_with_unit(h_fig, trace)
            + f'<extra>{trace.meta}</extra>'
        )
    return h_fig


def render_header(title):
    st.title(title)


def create_weather_map(location=None, zoom_start=DEFAULT_MAP_ZOOM, include_radar=True,
                       unit_system='metric'):
    tiles = 'https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png'
    attr = 'Map data: &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, <a href="http://viewfinderpanoramas.org">SRTM</a> | Map style: &copy; <a href="https://opentopomap.org">OpenTopoMap</a> (<a href="https://creativecommons.org/licenses/by-sa/3.0/">CC-BY-SA</a>)'
    weather_map = folium.Map(
        location=location or DEFAULT_MAP_CENTER,
        zoom_start=zoom_start,
        tiles=tiles,
        attr=attr,
        attribution_control=False,
    )
    folium.map.CustomPane(
        LOCATION_MARKER_PANE,
        z_index=675,
        pointer_events=False,
    ).add_to(weather_map)

    if include_radar:
        try:
            radar_frames = fetch_rainviewer_frames()
            mp.RainViewerRadarAnimation(radar_frames).add_to(weather_map)
        except mp.RainViewerError as e:
            st.warning(f"Radar overlay unavailable: {e}")

    folium.plugins.Geocoder().add_to(weather_map)
    folium.plugins.LocateControl(metric=unit_system == 'metric').add_to(weather_map)
    folium.plugins.MousePosition().add_to(weather_map)
    return weather_map


def create_location_marker(location):
    marker_group = folium.FeatureGroup(name='Selected location')
    marker = folium.CircleMarker(
        location=location,
        radius=5,
        color='#dc2626',
        weight=2,
        fill=True,
        fill_color='#dc2626',
        fill_opacity=1,
    )
    marker.options['pane'] = LOCATION_MARKER_PANE
    marker.add_to(marker_group)
    return marker_group


def store_point_forecast_location():
    map_data = st.session_state.get('weather_map', {})
    clicked_location = map_data.get('last_clicked')
    if clicked_location is not None:
        st.session_state['selected_location'] = [
            clicked_location['lat'],
            clicked_location['lng'],
        ]


def store_point_forecast(df, de, aq, unit_system):
    st.session_state.update(
        df=df,
        de=de,
        aq=aq,
        f_fig=make_forecast_plot(df, aq, unit_system),
        e_fig=make_ensemble_plot(de, df, unit_system),
        point_figure_units=unit_system,
    )


def render_point_forecast_tool(unit_system='metric', browser_location=None):
    render_header('Point Weather Forecasting')

    if browser_location is not None and 'selected_location' not in st.session_state:
        st.session_state['selected_location'] = list(browser_location)
        st.session_state['point_initial_center'] = browser_location

    selected_location = st.session_state.get(
        'selected_location', DEFAULT_MAP_CENTER)
    weather_map = create_weather_map(
        st.session_state.get('point_initial_center'), unit_system=unit_system)
    location_marker = create_location_marker(selected_location)

    cont1 = st.container(height=400)
    with cont1:
        st_folium(
            weather_map,
            width='stretch',
            height=340,
            key='weather_map',
            returned_objects=['last_clicked'],
            feature_group_to_add=location_marker,
            on_change=store_point_forecast_location,
        )
    selected_location = st.session_state.get(
        'selected_location', DEFAULT_MAP_CENTER)
    latitude = selected_location[0]
    longitude = selected_location[1]

    elevation_label = 'Unavailable'
    try:
        elevation_data = fetch_elevation(
            round(latitude, 4), round(longitude, 4))
        elevation = elevation_data.get('elevation', [None])[
            0] if 'elevation' in elevation_data else None
        if elevation is not None:
            value, unit = display_measurement(elevation, 'm', unit_system)
            elevation_label = f"{value:.1f} {unit}"
    except Exception as e:
        elevation_label = 'Error'
        if debug:
            st.error(f"Elevation fetch error: {e}")

    with st.container(
        horizontal=True,
        vertical_alignment='center',
        gap='xsmall',
    ):
        st.html(
            f'''<style>
                .location-summary {{
                    display: inline-flex;
                    align-items: center;
                    gap: 0.55rem;
                    min-height: 38px;
                    padding: 0.3rem 0.65rem;
                    border: 1px solid rgba(148, 163, 184, 0.45);
                    border-radius: 0.45rem;
                    background: rgba(248, 250, 252, 0.85);
                    white-space: nowrap;
                }}
                .location-summary-item + .location-summary-item {{
                    padding-left: 0.55rem;
                    border-left: 1px solid rgba(148, 163, 184, 0.35);
                }}
                .location-summary-label {{
                    margin-right: 0.22rem;
                    color: #64748b;
                    font-size: 0.68rem;
                    font-weight: 600;
                }}
                .location-summary-value {{
                    color: #0f172a;
                    font-size: 0.78rem;
                    font-weight: 650;
                }}
                @media (max-width: 640px) {{
                    .location-summary {{
                        gap: 0.32rem;
                        min-height: 34px;
                        padding: 0.22rem 0.42rem;
                    }}
                    .location-summary-item + .location-summary-item {{
                        padding-left: 0.32rem;
                    }}
                    .location-summary-label {{
                        display: block;
                        margin: 0;
                        font-size: 0.56rem;
                        line-height: 1;
                    }}
                    .location-summary-value {{ font-size: 0.67rem; }}
                }}
            </style>
            <div class="location-summary">
                <span class="location-summary-item">
                    <span class="location-summary-label">Lat</span>
                    <span class="location-summary-value">{latitude:.4f}</span>
                </span>
                <span class="location-summary-item">
                    <span class="location-summary-label">Lon</span>
                    <span class="location-summary-value">{longitude:.4f}</span>
                </span>
                <span class="location-summary-item">
                    <span class="location-summary-label">Elev</span>
                    <span class="location-summary-value">{elevation_label}</span>
                </span>
            </div>''',
            width='content',
        )
        fetch_forecast = st.button(
            label='Fetch forecast',
            help='Fetch weather for the selected map location.',
            type='primary',
        )

    if fetch_forecast:
        st.session_state.setdefault('selected_location', selected_location)
        try:
            df = fetch_forcast(latitude, longitude)
            aq = fetch_airquality(latitude, longitude)
            de = fetch_ensemble(latitude, longitude)
            store_point_forecast(df, de, aq, unit_system)
        except RuntimeError as e:
            st.error(f"Forecast data could not be fetched: {e}")

    ensemble_figure = st.session_state.get('e_fig')
    if ('df' in st.session_state and 'de' in st.session_state and (
        st.session_state.get('point_figure_units') != unit_system
        or ensemble_figure is None
        or (ensemble_figure.data and ensemble_figure.data[0].type == 'box')
    )):
        store_point_forecast(
            st.session_state['df'], st.session_state['de'],
            st.session_state.get('aq'), unit_system,
        )

    tabs = ['Forecast', 'Ensemble', 'Historical']
    tab_objs = st.tabs(tabs)
    for tab_name, tab_obj in zip(tabs, tab_objs):
        with tab_obj:
            if tab_name == 'Forecast':
                if 'f_fig' in st.session_state:
                    st.plotly_chart(st.session_state['f_fig'], width='stretch')
                else:
                    st.info('Forecast is ready after you click Fetch Forecast!')
            elif tab_name == 'Ensemble':
                if 'e_fig' in st.session_state:
                    st.plotly_chart(st.session_state['e_fig'], width='stretch')
                else:
                    st.info('Ensemble is ready after you click Fetch Forecast!')
            elif tab_name == 'Historical':
                years_back = st.slider(
                    'Years back', min_value=1, max_value=50, value=50, step=1)

                start_month = st.slider(
                    'Start month', min_value=1, max_value=12, value=1, step=1)

                default_labels = ['Temperature Max',
                                  'Temperature Min', 'Precipitation Sum']
                if 'historical_vars' in st.session_state:
                    default_labels = [label for label, var in HISTORICAL_VARIABLE_OPTIONS.items(
                    ) if var in st.session_state['historical_vars']]

                selected_labels = st.multiselect(
                    label='Historical outputs',
                    options=list(HISTORICAL_VARIABLE_OPTIONS.keys()),
                    default=default_labels,
                    key='historical_outputs',
                )

                selected_vars = [HISTORICAL_VARIABLE_OPTIONS[label]
                                 for label in selected_labels]

                h_fig = None
                if st.button(
                    label='Fetch Historical Weather',
                    help='Manual fetch for expensive historical archive data for the current location.',
                    type='secondary',
                    key='fetch_historical_button',
                ):
                    if not selected_vars:
                        st.warning(
                            'Please select at least one historical output before fetching.')
                    else:
                        st.session_state.setdefault('selected_location', selected_location)
                        try:
                            hist = fetch_historical(
                                latitude, longitude, selected_vars, years_back)
                            h_fig = make_historical_plot(
                                hist, selected_vars, start_month, unit_system)
                            st.session_state['historical'] = hist
                            st.session_state['historical_vars'] = selected_vars
                        except (RuntimeError, ValueError) as e:
                            st.error(
                                f"Historical data could not be fetched: {e}")

                can_plot_historical = (
                    'historical' in st.session_state
                    and selected_vars
                    and all(
                        variable in st.session_state.get('historical_vars', [])
                        for variable in selected_vars
                    )
                )

                if can_plot_historical:
                    try:
                        if h_fig is None:
                            h_fig = make_historical_plot(
                                st.session_state['historical'], selected_vars,
                                start_month, unit_system,
                            )
                        st.session_state['h_fig'] = h_fig
                    except ValueError as e:
                        can_plot_historical = False
                        st.session_state.pop('h_fig', None)
                        st.error(
                            f"Historical chart could not be rendered: {e}")
                elif 'historical' in st.session_state and selected_vars:
                    st.info(
                        'Fetch historical weather to update the chart for the selected outputs.')

                if can_plot_historical and 'h_fig' in st.session_state:
                    st.plotly_chart(st.session_state['h_fig'], width='stretch')

    st.caption(
        'Map data: OpenStreetMap, SRTM, OpenTopoMap. Radar imagery: Rain Viewer.')


def clear_route_results():
    for key in [
        'route_report',
        'route_units',
        'route_daily',
        'route_samples',
        'route_waypoint_schedule',
        'route_summary',
    ]:
        st.session_state.pop(key, None)


def clear_route_forecast_cache():
    clear_route_results()
    for key in [
        'route_sample_geometry',
        'route_forecasts',
        'route_forecast_signature',
        'route_geometry',
        'route_waypoint_distances_km',
        'route_path_label',
        'route_path_provider',
    ]:
        st.session_state.pop(key, None)


def clear_route_anchor_state():
    for key in list(st.session_state.keys()):
        if key.startswith('route_anchor_'):
            st.session_state.pop(key, None)


def handle_route_map_change():
    route_data = st.session_state.get('route_weather_map', {})
    clicked = route_data.get('last_clicked')
    if clicked is None:
        return

    click_token = f"{clicked['lat']:.6f},{clicked['lng']:.6f}"
    if click_token == st.session_state.get('route_last_click_token'):
        return

    st.session_state['route_last_click_token'] = click_token
    st.session_state.setdefault('route_initial_center', None)
    st.session_state.setdefault('route_waypoints', []).append(
        {
            'lat': clicked['lat'],
            'lng': clicked['lng'],
        }
    )
    clear_route_forecast_cache()


def route_path_provider_name(route_path_label):
    return 'Manual' if ROUTE_PATH_OPTIONS.get(route_path_label) is None else 'OpenRouteService'


def route_uses_openrouteservice(route_path_label):
    return route_path_provider_name(route_path_label) == 'OpenRouteService'


def clear_stale_route_path_cache(route_path_label):
    cached_signature = st.session_state.get('route_forecast_signature')
    if cached_signature and cached_signature.get('route_path') != route_path_label:
        clear_route_forecast_cache()


def build_route_feature_group(waypoints):
    route_features = folium.FeatureGroup(name='Route waypoints', overlay=True)
    if len(waypoints) >= 2:
        route_locations = [[point['lat'], point['lng']] for point in waypoints]
        route_geometry = st.session_state.get('route_geometry')
        route_path_label = st.session_state.get('route_path_label', 'Manual')
        has_openrouteservice_route = (
            route_geometry
            and len(route_geometry) >= 2
            and st.session_state.get('route_path_provider') == 'OpenRouteService'
            and route_uses_openrouteservice(route_path_label)
        )
        if has_openrouteservice_route:
            folium.PolyLine(
                locations=[[point['lat'], point['lng']]
                           for point in route_geometry],
                color='firebrick',
                weight=5,
                opacity=0.9,
                tooltip=f"OpenRouteService {route_path_label} route",
            ).add_to(route_features)
            folium.PolyLine(
                locations=route_locations,
                color='#64748b',
                weight=2,
                opacity=0.45,
                dash_array='6,8',
                tooltip='Selected waypoint control line',
            ).add_to(route_features)
        else:
            folium.PolyLine(
                locations=route_locations,
                color='firebrick',
                weight=4,
                opacity=0.85,
                tooltip='Manual waypoint route',
            ).add_to(route_features)

    for index, waypoint in enumerate(waypoints, start=1):
        folium.Marker(
            location=[waypoint['lat'], waypoint['lng']],
            tooltip=f"Waypoint {index}",
            popup=f"Waypoint {index}: {waypoint['lat']:.5f}, {waypoint['lng']:.5f}",
        ).add_to(route_features)

    return route_features


def render_route_path_status(route_path_label, waypoints):
    cached_label = st.session_state.get('route_path_label')
    cached_provider = st.session_state.get('route_path_provider')
    has_route_geometry = bool(st.session_state.get('route_geometry'))

    if (
        route_uses_openrouteservice(route_path_label)
        and has_route_geometry
        and cached_label == route_path_label
        and cached_provider == 'OpenRouteService'
    ):
        st.markdown(
            f"""
            <div style="font-size:0.9rem; color:#334155; line-height:1.5;">
              <span style="display:inline-block; width:34px; border-top:5px solid firebrick; margin:0 8px 4px 0;"></span>
              OpenRouteService {route_path_label} route
              <span style="display:inline-block; width:34px; border-top:2px dashed #64748b; margin:0 8px 4px 20px;"></span>
              selected waypoint line
            </div>
            """,
            unsafe_allow_html=True,
        )
    elif route_uses_openrouteservice(route_path_label):
        st.caption(
            f"OpenRouteService {route_path_label} selected. Fetch Route Weather to draw the snapped path; "
            "until then the map shows your selected waypoint segments."
        )
    elif len(waypoints) >= 2:
        st.caption(
            'Manual route: solid red line follows the selected waypoint segments.')
    else:
        st.caption('Add at least two waypoints to draw a route.')


def render_route_map(waypoints, route_path_label, unit_system='metric',
                     browser_location=None):
    if browser_location is not None:
        st.session_state.setdefault(
            'route_initial_center', None if waypoints else browser_location)
    route_map = create_weather_map(
        st.session_state.get('route_initial_center'), unit_system=unit_system)

    with st.container(height=430):
        st_folium(
            route_map,
            width='stretch',
            height=370,
            key='route_weather_map',
            returned_objects=['last_clicked'],
            feature_group_to_add=build_route_feature_group(waypoints),
            on_change=handle_route_map_change,
        )
    render_route_path_status(route_path_label, waypoints)
    st.caption(
        'Map data: OpenStreetMap, SRTM, OpenTopoMap. Radar imagery: Rain Viewer.')


def render_route_waypoint_controls(waypoints):
    col1, col2, col3, col4 = st.columns([1, 1, 1.2, 2.8])
    with col1:
        if st.button('Undo last waypoint', disabled=not waypoints, key='undo_route_waypoint'):
            st.session_state.setdefault('route_waypoints', []).pop()
            st.session_state.pop('route_last_click_token', None)
            clear_route_forecast_cache()
            st.rerun()
    with col2:
        if st.button('Clear route', disabled=not waypoints, key='clear_route'):
            st.session_state['route_waypoints'] = []
            st.session_state.pop('route_last_click_token', None)
            clear_route_anchor_state()
            clear_route_forecast_cache()
            st.rerun()
    with col3:
        if st.button('Mirror waypoints', disabled=len(waypoints) < 2, key='mirror_route_waypoints'):
            mirrored_waypoints = [
                {'lat': waypoint['lat'], 'lng': waypoint['lng']}
                for waypoint in reversed(waypoints[:-1])
            ]
            st.session_state.setdefault(
                'route_waypoints', []).extend(mirrored_waypoints)
            st.session_state.pop('route_last_click_token', None)
            clear_route_forecast_cache()
            st.rerun()

    if waypoints:
        waypoint_table = pd.DataFrame(
            [
                {
                    'Waypoint': index,
                    'Latitude': round(waypoint['lat'], 5),
                    'Longitude': round(waypoint['lng'], 5),
                }
                for index, waypoint in enumerate(waypoints, start=1)
            ]
        )
        st.dataframe(waypoint_table, width='stretch', hide_index=True)
    else:
        st.info('Click the route map to add at least two waypoints.')


def route_local_now():
    # The browser reports the number of minutes from local time to UTC.
    offset_minutes = getattr(st.context, 'timezone_offset', None) or 0
    utc_now = pd.Timestamp.now('UTC').tz_localize(None)
    return utc_now - pd.Timedelta(minutes=offset_minutes)


def route_end_default(waypoints, start_dt):
    duration_hours = 2.0
    if len(waypoints) >= 2:
        duration_hours = max(
            1.0,
            cumulative_route_distances(waypoints)[-1] / 5.0,
        )
    return (pd.Timestamp(start_dt) + pd.Timedelta(hours=duration_hours)).to_pydatetime()


def configured_openrouteservice_api_key():
    env_key = os.environ.get('OPENROUTESERVICE_API_KEY')
    if env_key:
        return env_key

    try:
        return st.secrets.get('OPENROUTESERVICE_API_KEY')
    except Exception:
        return None


def render_route_path_controls():
    col1, col2 = st.columns([1, 2])
    with col1:
        route_path_label = st.selectbox(
            'Route path',
            options=list(ROUTE_PATH_OPTIONS.keys()),
            index=0,
            key='route_path_label_select',
            help='Manual uses straight waypoint segments. Other modes snap the route with OpenRouteService when you fetch.',
        )

    profile = ROUTE_PATH_OPTIONS[route_path_label]
    api_key = None
    with col2:
        if profile is None:
            st.caption(
                'Manual route: weather samples follow straight lines between waypoints.')
        else:
            configured_key = configured_openrouteservice_api_key()
            if configured_key:
                api_key = configured_key
                st.caption(
                    'Using OpenRouteService API key from environment or Streamlit secrets.')
            else:
                api_key = st.text_input(
                    'OpenRouteService API key',
                    type='password',
                    key='route_openrouteservice_api_key',
                    help='Used only when Fetch Route Weather is clicked.',
                )

    return route_path_label, profile, api_key


def active_route_waypoint_distances(waypoints):
    distances = st.session_state.get('route_waypoint_distances_km')
    if distances and len(distances) == len(waypoints):
        return distances
    return None


def collect_route_anchor_times_from_state(waypoints):
    anchor_times = {}
    for index in range(1, max(1, len(waypoints) - 1)):
        if not st.session_state.get(f"route_anchor_enabled_{index}"):
            continue

        anchor_date = st.session_state.get(f"route_anchor_date_{index}")
        anchor_time = st.session_state.get(f"route_anchor_time_{index}")
        if anchor_date is not None and anchor_time is not None:
            anchor_times[index] = datetime.combine(anchor_date, anchor_time)
    return anchor_times


def clamp_date(value, min_date, max_date):
    date_value = pd.Timestamp(value).date()
    if date_value < min_date:
        return min_date
    if date_value > max_date:
        return max_date
    return date_value


def initialize_bounded_date_state(key, default_value, min_date, max_date):
    clamped_default = clamp_date(default_value, min_date, max_date)
    current_value = st.session_state.get(key)
    if current_value is None:
        st.session_state[key] = clamped_default
    else:
        st.session_state[key] = clamp_date(current_value, min_date, max_date)
    return st.session_state[key]


def store_route_sample_spacing(widget_key, unit_system):
    spacing = st.session_state[widget_key]
    if unit_system == 'imperial':
        spacing *= KM_PER_MILE
    st.session_state['route_spacing_km'] = max(0.1, min(50.0, spacing))


def render_route_sample_spacing(unit_system):
    # Only user edits write back to the unrounded spacing used by the route.
    spacing_km = st.session_state.setdefault('route_spacing_km', 10.0)
    widget_key = f'route_spacing_input_{unit_system}'
    precision = 2 if unit_system == 'imperial' else 1
    value, unit = display_measurement(spacing_km, 'km', unit_system)
    minimum, _ = display_measurement(0.1, 'km', unit_system)
    maximum, _ = display_measurement(50.0, 'km', unit_system)
    st.number_input(
        f'Sample spacing ({unit})',
        min_value=round(minimum, precision),
        max_value=round(maximum, precision),
        value=round(value, precision),
        step=0.1,
        format=f'%.{precision}f',
        key=widget_key,
        on_change=store_route_sample_spacing,
        args=(widget_key, unit_system),
    )
    return spacing_km


def render_route_timing_controls(waypoints, route_now, unit_system='metric'):
    default_start = route_now.ceil('h').to_pydatetime()
    default_end = route_end_default(waypoints, default_start)
    route_date_min = route_now.date()
    route_date_max = route_date_min + timedelta(days=15)
    default_start_date = initialize_bounded_date_state(
        'route_start_date',
        default_start.date(),
        route_date_min,
        route_date_max,
    )

    col1, col2, col3, col4 = st.columns(4)
    with col1:
        route_start_date = st.date_input(
            'Start date',
            value=default_start_date,
            min_value=route_date_min,
            max_value=route_date_max,
            key='route_start_date',
        )
    with col2:
        route_start_time = st.time_input(
            'Start time',
            value=default_start.time(),
            step=timedelta(minutes=15),
            key='route_start_time',
        )
    route_end_min = max(route_date_min, route_start_date)
    default_end_date = initialize_bounded_date_state(
        'route_end_date',
        default_end.date(),
        route_end_min,
        route_date_max,
    )
    with col3:
        route_end_date = st.date_input(
            'End date',
            value=default_end_date,
            min_value=route_end_min,
            max_value=route_date_max,
            key='route_end_date',
        )
    with col4:
        route_end_time = st.time_input(
            'End time',
            value=default_end.time().replace(second=0, microsecond=0),
            step=timedelta(minutes=15),
            key='route_end_time',
        )

    col1, col2 = st.columns([1, 3])
    with col1:
        spacing_km = render_route_sample_spacing(unit_system)
    with col2:
        max_samples = st.slider(
            'Max sample points',
            min_value=5,
            max_value=300,
            value=40,
            step=5,
            key='route_max_samples',
        )
        st.caption(
            'Caps automatic spacing samples. Selected waypoints are always included in addition to this cap.')

    start_dt = datetime.combine(route_start_date, route_start_time)
    end_dt = datetime.combine(route_end_date, route_end_time)

    anchor_times = collect_route_anchor_times_from_state(waypoints)
    waypoint_distances = active_route_waypoint_distances(waypoints)
    if len(waypoints) >= 3:
        try:
            estimated_etas = calculate_route_waypoint_times(
                waypoints,
                start_dt,
                end_dt,
                anchor_times,
                waypoint_distances=waypoint_distances,
            )
        except ValueError:
            estimated_etas = [pd.Timestamp(start_dt)] * len(waypoints)

        with st.expander('Waypoint arrival anchors', expanded=True):
            st.caption(
                'Start and end use the route times above. Add optional times only for interior waypoints where your pace changes.')
            for index, waypoint in enumerate(waypoints):
                if index == 0:
                    st.write(f"Waypoint 1: {start_dt:%Y-%m-%d %H:%M}")
                    continue
                if index == len(waypoints) - 1:
                    st.write(f"Waypoint {index + 1}: {end_dt:%Y-%m-%d %H:%M}")
                    continue

                default_eta = estimated_etas[index].to_pydatetime()
                cols = st.columns([1.2, 1, 1])
                with cols[0]:
                    enabled = st.checkbox(
                        f"Waypoint {index + 1}",
                        key=f"route_anchor_enabled_{index}",
                    )
                with cols[1]:
                    if enabled:
                        anchor_date = st.date_input(
                            f"Date {index + 1}",
                            value=default_eta.date(),
                            key=f"route_anchor_date_{index}",
                        )
                    else:
                        anchor_date = default_eta.date()
                        st.text_input(
                            f"Date {index + 1}",
                            value=anchor_date.isoformat(),
                            disabled=True,
                        )
                with cols[2]:
                    if enabled:
                        anchor_time = st.time_input(
                            f"Time {index + 1}",
                            value=default_eta.time().replace(second=0, microsecond=0),
                            step=timedelta(minutes=15),
                            key=f"route_anchor_time_{index}",
                        )
                    else:
                        anchor_time = default_eta.time().replace(second=0, microsecond=0)
                        st.text_input(
                            f"Time {index + 1}",
                            value=anchor_time.strftime('%H:%M'),
                            disabled=True,
                        )
                if enabled:
                    anchor_times[index] = datetime.combine(
                        anchor_date, anchor_time)

    elif len(waypoints) >= 2:
        st.caption(
            'Waypoint 1 uses the start time and the final waypoint uses the end time.')

    return start_dt, end_dt, spacing_km, max_samples, anchor_times


def add_route_night_shading(route_fig, route_daily, x_start, x_end):
    if route_daily is None or route_daily.empty:
        return
    if not {'time', 'sunrise', 'sunset'}.issubset(route_daily.columns):
        return

    x_start = pd.Timestamp(x_start)
    x_end = pd.Timestamp(x_end)
    daily = route_daily.copy()
    for column in ['time', 'sunrise', 'sunset']:
        daily[column] = pd.to_datetime(daily[column])
    daily = daily.sort_values('time')

    previous_sunset = None
    for _, row in daily.iterrows():
        route_fig.add_vline(
            x=row['time'], row='all', col=1, opacity=0.05, line=dict(color='rgb(100,100,100)')
        )
        if previous_sunset is not None:
            shade_start = max(previous_sunset, x_start)
            shade_end = min(row['sunrise'], x_end)
            if shade_end <= shade_start:
                previous_sunset = row['sunset']
                continue
            route_fig.add_vrect(
                x0=shade_start,
                x1=shade_end,
                fillcolor='rgb(100,100,100)',
                opacity=0.05,
                line_width=0,
            )
        previous_sunset = row['sunset']


def make_route_plot(report, units, route_daily=None, unit_system='metric'):
    route_hourly, units = weather_for_display(report, units, unit_system)
    x_start = pd.to_datetime(route_hourly['time']).min()
    x_end = pd.to_datetime(route_hourly['time']).max()
    precip_bins = route_precipitation_bins(route_hourly)
    precip_unit = units['rain']
    snow_depth = precip_bins['snowfall'] * (10 if units['snowfall'] == 'cm' else 1)
    freezing, _ = display_measurement(0, '°C', unit_system)
    if 'is_route_sample' in route_hourly.columns:
        route_samples = route_hourly[route_hourly['is_route_sample'].astype(
            bool)]
    else:
        route_samples = route_hourly.iloc[0:0]

    route_fig = make_subplots(
        rows=6,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.02,
        specs=[
            [{'secondary_y': True}],
            [{'secondary_y': True}],
            [{'secondary_y': True}],
            [{'secondary_y': True}],
            [{'secondary_y': True}],
            [{'secondary_y': True}],
        ],
    )

    if 'elevation' in route_hourly.columns and route_hourly['elevation'].notna().any():
        route_fig.add_trace(
            go.Scatter(
                x=route_hourly['time'],
                y=route_hourly['elevation'],
                name='Elevation',
                fill='tozeroy',
                line=dict(color='saddlebrown', width=2),
                fillcolor='rgba(139, 92, 45, 0.22)',
                customdata=route_hourly[['distance_km']].to_numpy(),
                hovertemplate=(
                    f'Elevation %{{y:.0f}} {units["elevation"]}<br>'
                    f'Distance %{{customdata[0]:.2f}} {units["distance_km"]}'
                    '<br>%{x}<extra></extra>'
                ),
                legendgroup='profile',
            ),
            secondary_y=False,
            row=1,
            col=1,
        )

    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=route_hourly['temperature_2m'], name='Temperature', line=dict(color='firebrick'), opacity=1, legendgroup='1',
        ),
        secondary_y=False, row=2, col=1,
    )
    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=route_hourly['apparent_temperature'], name='Feels like', line=dict(color='firebrick'), opacity=0.4, legendgroup='1',
        ),
        secondary_y=False, row=2, col=1,
    )
    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=route_hourly['dew_point_2m'], name='Dewpoint', line=dict(color='forestgreen'), opacity=0.4, legendgroup='1',
        ),
        secondary_y=False, row=2, col=1,
    )
    route_fig.add_hline(
        y=freezing, row=2, col=1, opacity=0.5, line=dict(color='rgb(0,0,255)')
    )

    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=route_hourly['relative_humidity_2m'], name='Humidity', line=dict(color='darkblue'), opacity=0.4, legendgroup='1',
        ),
        secondary_y=False, row=3, col=1,
    )

    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=route_hourly['precipitation_probability'], name='Precip. %', fill='tozeroy', line_color='rgba(165,210,225,0.8)', fillcolor='rgba(165,210,225,0.8)', legendgroup='2',
        ),
        secondary_y=False, row=4, col=1,
    )
    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=moving_average(route_hourly['cloud_cover'], 3), fill='tozeroy', line_color='rgba(0,0,0,0.1)', fillcolor='rgba(0,0,0,0.1)', name='Cloud Cover', legendgroup='2',
        ),
        secondary_y=False, row=4, col=1,
    )
    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=moving_average(route_hourly['surface_pressure'], 3), name='Pressure', legendgroup='2', line=dict(color='rgba(0,0,0,0.95)')
        ),
        secondary_y=True, row=4, col=1,
    )
    route_fig.add_trace(
        go.Bar(
            x=precip_bins['time'],
            y=precip_bins['rain'],
            width=60 * 60 * 1000,
            name='Rain',
            legendgroup='3',
            hovertemplate=f'Rain %{{y:.2f}} {precip_unit}<br>1h bin centered %{{x}}<extra></extra>',
        ),
        secondary_y=False, row=5, col=1,
    )
    route_fig.add_trace(
        go.Bar(
            x=precip_bins['time'],
            y=precip_bins['showers'],
            width=60 * 60 * 1000,
            name='Shower',
            legendgroup='3',
            hovertemplate=f'Showers %{{y:.2f}} {precip_unit}<br>1h bin centered %{{x}}<extra></extra>',
        ),
        secondary_y=False, row=5, col=1,
    )
    route_fig.add_trace(
        go.Bar(
            x=precip_bins['time'],
            y=snow_depth,
            width=60 * 60 * 1000,
            name='Snow',
            legendgroup='3',
            hovertemplate=f'Snow depth %{{y:.2f}} {precip_unit}<br>1h bin centered %{{x}}<extra></extra>',
        ),
        secondary_y=False, row=5, col=1,
    )

    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=moving_average(route_hourly['wind_speed_10m'], 3), name='Wind Speed', legendgroup='4', line=dict(color='royalblue'),
        ),
        secondary_y=False, row=6, col=1,
    )
    route_fig.add_trace(
        go.Scatter(
            x=route_hourly['time'], y=moving_average(route_hourly['wind_gusts_10m'], 3), name='Wind Gusts', legendgroup='4', line=dict(color='darkorange'),
        ),
        secondary_y=False, row=6, col=1,
    )

    marker_specs = [
        ('elevation', 1, False, 'Elevation sample', 'saddlebrown'),
        ('temperature_2m', 2, False, 'Temperature sample', 'firebrick'),
        ('apparent_temperature', 2, False,
         'Feels-like sample', 'rgba(178,34,34,0.55)'),
        ('dew_point_2m', 2, False, 'Dewpoint sample', 'forestgreen'),
        ('relative_humidity_2m', 3, False, 'Humidity sample', 'darkblue'),
        ('precipitation_probability', 4, False,
         'Precip. % sample', 'rgba(74,144,164,0.9)'),
        ('cloud_cover', 4, False, 'Cloud sample', 'rgba(80,80,80,0.65)'),
        ('surface_pressure', 4, True, 'Pressure sample', 'black'),
        ('wind_speed_10m', 6, False, 'Wind sample', 'royalblue'),
        ('wind_gusts_10m', 6, False, 'Gust sample', 'darkorange'),
    ]
    for column, row, secondary_y, name, color in marker_specs:
        if column not in route_samples.columns or route_samples.empty:
            continue
        route_fig.add_trace(
            go.Scatter(
                x=route_samples['time'],
                y=route_samples[column],
                mode='markers',
                marker=dict(color=color, size=4,
                            symbol='circle', opacity=0.75),
                name=name,
                legendgroup='route_samples',
                showlegend=False,
            ),
            secondary_y=secondary_y,
            row=row,
            col=1,
        )
    route_fig.add_vline(
        x=route_hourly['time'].iloc[0], row='all', col=1, opacity=0.5, line=dict(color='rgb(100,100,100)')
    )
    add_route_night_shading(route_fig, route_daily, x_start, x_end)
    route_fig.update_layout(
        hovermode='x',
        hoverlabel=dict(bgcolor='rgba(255,255,255,0.5)'),
        legend_tracegroupgap=90,
        height=1450,
        barmode='stack',
        legend=dict(orientation='h', groupclick='toggleitem'),
    )
    for row in range(1, 7):
        route_fig.update_xaxes(showticklabels=True, range=[
                               x_start, x_end], row=row, col=1)
    route_fig.update_yaxes(title_text='Elevation',
                           ticksuffix=units['elevation'], row=1, col=1, secondary_y=False)
    route_fig.update_yaxes(title_text='Temperature', ticksuffix=units.get(
        'temperature_2m', ''), row=2, col=1, secondary_y=False)
    route_fig.update_yaxes(title_text='Relative Humidity %', ticksuffix=units.get(
        'relative_humidity_2m', ''), range=[0, 100], row=3, col=1, secondary_y=False)
    route_fig.update_yaxes(title_text='Precipitation &</br></br> Cloud Cover %', ticksuffix=units.get(
        'precipitation_probability', ''), range=[0, 100], row=4, col=1, secondary_y=False)
    route_fig.update_yaxes(
        ticksuffix=units['surface_pressure'],
        rangemode='nonnegative', showgrid=False, showticklabels=False,
        row=4, col=1, secondary_y=True)
    route_fig.update_yaxes(title_text='Precipitation', ticksuffix=units.get(
        'precipitation', units.get('rain', '')), rangemode='nonnegative', row=5, col=1, secondary_y=False)
    route_fig.update_yaxes(
        showgrid=False, showticklabels=False, row=5, col=1, secondary_y=True)
    route_fig.update_yaxes(title_text='Wind Speed', ticksuffix=units.get(
        'wind_speed_10m', ''), rangemode='nonnegative', row=6, col=1, secondary_y=False)
    route_fig.update_yaxes(
        showgrid=False, showticklabels=False, row=6, col=1, secondary_y=True)
    for trace in route_fig.data:
        if trace.hovertemplate is None:
            trace.hovertemplate = (
                f'{trace.name}<br>%{{x}}<br>'
                + hover_value_with_unit(route_fig, trace)
                + '<extra></extra>'
            )
    return route_fig


def format_route_report_table(report, units=None, unit_system='metric'):
    table, units = weather_for_display(report, units or {}, unit_system)
    table['time'] = pd.to_datetime(
        table['time']).dt.strftime('%Y-%m-%d %H:%M:%S')
    columns = [
        'time',
        'is_route_sample',
        'waypoint',
        'distance_km',
        'elevation',
        'lat',
        'lng',
        'temperature_2m',
        'apparent_temperature',
        'precipitation_probability',
        'rain',
        'showers',
        'snowfall',
        'wind_speed_10m',
        'wind_gusts_10m',
        'uv_index',
        'visibility',
        'hazards',
    ]
    table = table[[column for column in columns if column in table.columns]]
    if 'is_route_sample' in table.columns:
        table['is_route_sample'] = table['is_route_sample'].map(
            lambda value: 'Yes' if value else '')
    for column in table.select_dtypes(include='number').columns:
        table[column] = table[column].round(2)
    return table.rename(
        columns={
            'time': 'Time',
            'is_route_sample': 'Sample',
            'waypoint': 'Waypoint',
            'distance_km': f'Distance {units["distance_km"]}',
            'elevation': f'Elevation {units["elevation"]}',
            'lat': 'Latitude',
            'lng': 'Longitude',
            'temperature_2m': f'Temp {units["temperature_2m"]}',
            'apparent_temperature': f'Feels Like {units["apparent_temperature"]}',
            'precipitation_probability': 'Precip %',
            'rain': f'Rain {units["rain"]}',
            'showers': f'Showers {units["showers"]}',
            'snowfall': f'Snowfall {units["snowfall"]}',
            'wind_speed_10m': f'Wind {units["wind_speed_10m"]}',
            'wind_gusts_10m': f'Gusts {units["wind_gusts_10m"]}',
            'uv_index': 'UV',
            'visibility': f'Visibility {units["visibility"]}',
            'hazards': 'Hazards',
        }
    )


def route_forecast_signature(waypoints, spacing_km, max_samples, route_path_label):
    return {
        'waypoints': [
            (round(waypoint['lat'], 6), round(waypoint['lng'], 6))
            for waypoint in waypoints
        ],
        'spacing_km': float(spacing_km),
        'max_samples': int(max_samples),
        'route_path': route_path_label,
    }


def resolve_route_path(waypoints, route_path_label, route_profile, openrouteservice_api_key):
    if route_profile is None:
        return {
            'geometry': [
                {'lat': waypoint['lat'], 'lng': waypoint['lng']}
                for waypoint in waypoints
            ],
            'waypoint_distances_km': cumulative_route_distances(waypoints),
            'distance_km': cumulative_route_distances(waypoints)[-1],
            'duration_seconds': None,
        }

    if not openrouteservice_api_key:
        raise ValueError(
            'OpenRouteService API key is required for snapped route paths.')

    return fetch_openrouteservice_route(
        waypoints,
        route_profile,
        openrouteservice_api_key,
    )


def store_route_report_from_cache(waypoints, start_dt, end_dt, anchor_times):
    if len(waypoints) < 2:
        raise ValueError(
            'Add at least two route waypoints before building a route report.')

    if 'route_sample_geometry' not in st.session_state or 'route_forecasts' not in st.session_state:
        raise ValueError('Fetch route weather before adjusting route timing.')

    waypoint_distances = st.session_state.get('route_waypoint_distances_km')
    waypoint_etas = calculate_route_waypoint_times(
        waypoints,
        start_dt,
        end_dt,
        anchor_times,
        waypoint_distances=waypoint_distances,
    )
    route_samples = attach_route_sample_etas(
        st.session_state['route_sample_geometry'],
        waypoints,
        waypoint_etas,
        waypoint_distances=waypoint_distances,
    )
    report, units = build_route_hourly_report(
        route_samples,
        st.session_state['route_forecasts'],
    )
    route_daily = route_sun_daily(st.session_state['route_forecasts'])

    total_distance = waypoint_distances[-1] if waypoint_distances else cumulative_route_distances(
        waypoints)[-1]
    route_duration = waypoint_etas[-1] - pd.Timestamp(start_dt)

    st.session_state['route_report'] = report
    st.session_state['route_units'] = units
    st.session_state['route_daily'] = route_daily
    st.session_state['route_samples'] = route_samples
    st.session_state['route_waypoint_schedule'] = pd.DataFrame(
        {
            'Waypoint': list(range(1, len(waypoints) + 1)),
            'ETA': waypoint_etas,
            'Distance km': waypoint_distances if waypoint_distances else cumulative_route_distances(waypoints),
            'Latitude': [waypoint['lat'] for waypoint in waypoints],
            'Longitude': [waypoint['lng'] for waypoint in waypoints],
        }
    )
    st.session_state['route_summary'] = {
        'distance_km': total_distance,
        'duration_hours': route_duration.total_seconds() / 3600,
        'sample_count': len(route_samples),
        'finish_time': waypoint_etas[-1],
        'path_label': st.session_state.get('route_path_label', 'Manual'),
        'path_provider': st.session_state.get('route_path_provider', 'Manual'),
    }


def fetch_and_store_route_weather(
    waypoints,
    start_dt,
    end_dt,
    spacing_km,
    max_samples,
    anchor_times,
    route_path_label,
    route_profile,
    openrouteservice_api_key,
    route_now,
):
    if len(waypoints) < 2:
        raise ValueError(
            'Add at least two route waypoints before fetching route weather.')

    route_path = resolve_route_path(
        waypoints,
        route_path_label,
        route_profile,
        openrouteservice_api_key,
    )
    route_geometry = route_path['geometry']
    waypoint_distances = route_path['waypoint_distances_km']

    waypoint_etas = calculate_route_waypoint_times(
        waypoints,
        start_dt,
        end_dt,
        anchor_times,
        waypoint_distances=waypoint_distances,
    )
    route_sample_geometry = sample_route(
        route_geometry,
        spacing_km=spacing_km,
        max_samples=max_samples,
        forced_points=waypoints,
        forced_distances=waypoint_distances,
    )
    forecast_days = route_forecast_days_needed(waypoint_etas[-1], now=route_now)
    forecasts = fetch_route_forecasts(
        route_sample_geometry, forecast_days=forecast_days)

    st.session_state['route_sample_geometry'] = route_sample_geometry
    st.session_state['route_forecasts'] = forecasts
    st.session_state['route_geometry'] = route_geometry
    st.session_state['route_waypoint_distances_km'] = waypoint_distances
    st.session_state['route_path_label'] = route_path_label
    st.session_state['route_path_provider'] = route_path_provider_name(
        route_path_label)
    st.session_state['route_forecast_signature'] = route_forecast_signature(
        waypoints,
        spacing_km,
        max_samples,
        route_path_label,
    )
    store_route_report_from_cache(waypoints, start_dt, end_dt, anchor_times)


def sync_cached_route_report(waypoints, start_dt, end_dt, spacing_km, max_samples, anchor_times, route_path_label):
    if 'route_forecasts' not in st.session_state:
        return

    current_signature = route_forecast_signature(
        waypoints, spacing_km, max_samples, route_path_label)
    if st.session_state.get('route_forecast_signature') != current_signature:
        clear_route_forecast_cache()
        st.info(
            'Route geometry or sample settings changed. Fetch Route Weather again for this route.')
        return

    try:
        store_route_report_from_cache(
            waypoints, start_dt, end_dt, anchor_times)
    except (ValueError, RouteWeatherError) as e:
        clear_route_results()
        st.warning(f"Route timing could not be re-interpolated: {e}")


def render_route_results(unit_system='metric'):
    if 'route_report' not in st.session_state:
        return

    summary = st.session_state['route_summary']
    path_provider = summary.get('path_provider', 'Manual')
    path_label = summary.get('path_label', 'Manual')
    if path_provider == 'OpenRouteService':
        st.caption(
            f"Route path: OpenRouteService {path_label}. Weather samples follow the red snapped route on the map.")
    else:
        st.caption('Route path: Manual waypoint segments.')

    col1, col2, col3, col4 = st.columns(4)
    with col1:
        distance, unit = display_measurement(summary['distance_km'], 'km', unit_system)
        st.metric('Distance', f'{distance:.1f} {unit}')
    with col2:
        st.metric('Duration', f"{summary['duration_hours']:.1f} hr")
    with col3:
        st.metric('Samples', summary['sample_count'])
    with col4:
        st.metric('Finish', pd.Timestamp(
            summary['finish_time']).strftime('%Y-%m-%d %H:%M'))

    report = st.session_state['route_report']
    units = st.session_state['route_units']
    route_fig = make_route_plot(report, units, st.session_state['route_daily'], unit_system)
    st.plotly_chart(route_fig, width='stretch')

    if 'route_waypoint_schedule' in st.session_state:
        waypoint_schedule = st.session_state['route_waypoint_schedule'].copy()
        waypoint_schedule['ETA'] = pd.to_datetime(
            waypoint_schedule['ETA']).dt.strftime('%Y-%m-%d %H:%M')
        waypoint_schedule[['Latitude', 'Longitude']] = waypoint_schedule[[
            'Latitude', 'Longitude']].round(5)
        if 'Distance km' in waypoint_schedule.columns:
            distance, unit = display_measurement(
                waypoint_schedule['Distance km'], 'km', unit_system)
            waypoint_schedule['Distance km'] = distance.round(2)
            waypoint_schedule = waypoint_schedule.rename(
                columns={'Distance km': f'Distance {unit}'})
        st.dataframe(waypoint_schedule, width='stretch', hide_index=True)

    st.dataframe(
        format_route_report_table(report, units, unit_system),
        width='stretch',
        hide_index=True,
    )


def render_route_weather_tool(unit_system='metric', browser_location=None):
    render_header('Route Weather')

    st.session_state.setdefault('route_waypoints', [])
    waypoints = st.session_state['route_waypoints']

    route_path_label, route_profile, openrouteservice_api_key = render_route_path_controls()
    clear_stale_route_path_cache(route_path_label)
    render_route_map(waypoints, route_path_label, unit_system, browser_location)
    render_route_waypoint_controls(waypoints)
    route_now = route_local_now()
    start_dt, end_dt, spacing_km, max_samples, anchor_times = render_route_timing_controls(
        waypoints, route_now, unit_system)

    if st.button(
        'Fetch Route Weather',
        type='primary',
        disabled=len(waypoints) < 2,
        key='fetch_route_weather',
    ):
        try:
            clear_route_results()
            fetch_and_store_route_weather(
                waypoints,
                start_dt,
                end_dt,
                spacing_km,
                max_samples,
                anchor_times,
                route_path_label,
                route_profile,
                openrouteservice_api_key,
                route_now,
            )
            st.rerun()
        except (RuntimeError, ValueError, RouteWeatherError) as e:
            clear_route_results()
            st.error(f"Route weather could not be fetched: {e}")
    else:
        sync_cached_route_report(
            waypoints,
            start_dt,
            end_dt,
            spacing_km,
            max_samples,
            anchor_times,
            route_path_label,
        )

    render_route_results(unit_system)


def sidebar_graphic_data_uri():
    try:
        encoded = base64.b64encode(
            SIDEBAR_GRAPHIC_PATH.read_bytes()).decode('ascii')
    except OSError:
        return ''
    return f"data:image/svg+xml;base64,{encoded}"


def selected_tool_key():
    tool_key = st.query_params.get('tool', 'point')
    if isinstance(tool_key, list):
        tool_key = tool_key[0] if tool_key else 'point'
    if tool_key not in TOOL_OPTIONS:
        return 'point'
    return tool_key


def render_sidebar_navigation(active_tool_key):
    graphic_uri = sidebar_graphic_data_uri()
    graphic_html = (
        f'<img class="tool-sidebar-graphic" src="{graphic_uri}" alt="" />'
        if graphic_uri
        else '<div class="tool-sidebar-graphic-fallback"></div>'
    )
    point_active = 'active' if active_tool_key == 'point' else ''
    route_active = 'active' if active_tool_key == 'route' else ''

    st.sidebar.markdown(
        f"""
        <style>
            [data-testid="stSidebar"] .tool-sidebar-brand {{
                display: flex;
                align-items: center;
                gap: 0.7rem;
                margin: 0.2rem 0 1.2rem;
            }}
            [data-testid="stSidebar"] .tool-sidebar-graphic {{
                width: 86px;
                height: auto;
                border-radius: 16px;
                box-shadow: 0 12px 30px rgba(15, 23, 42, 0.12);
            }}
            [data-testid="stSidebar"] .tool-sidebar-graphic-fallback {{
                width: 86px;
                height: 58px;
                border-radius: 16px;
                background: linear-gradient(135deg, #e0f2fe, #fef3c7);
                box-shadow: 0 12px 30px rgba(15, 23, 42, 0.12);
            }}
            [data-testid="stSidebar"] .tool-sidebar-title {{
                color: #0f172a;
                font-size: 1.05rem;
                font-weight: 700;
                line-height: 1.15;
            }}
            [data-testid="stSidebar"] .tool-sidebar-nav {{
                display: flex;
                flex-direction: column;
                gap: 0.15rem;
                margin-top: 0.35rem;
            }}
            [data-testid="stSidebar"] .tool-sidebar-link {{
                color: #334155;
                display: block;
                font-size: 1rem;
                font-weight: 600;
                line-height: 1.2;
                padding: 0.62rem 0.7rem;
                border-radius: 8px;
                text-decoration: none;
                border-left: 3px solid transparent;
            }}
            [data-testid="stSidebar"] .tool-sidebar-link:hover {{
                color: #0f172a;
                background: rgba(14, 165, 233, 0.09);
                text-decoration: none;
            }}
            [data-testid="stSidebar"] .tool-sidebar-link.active {{
                color: #0f172a;
                background: rgba(15, 23, 42, 0.06);
                border-left-color: #ef4444;
            }}
        </style>
        <div class="tool-sidebar-brand">
            {graphic_html}
            <div class="tool-sidebar-title">Meteopy</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    units = st.sidebar.segmented_control(
        'Units', ['Metric', 'Imperial'], default='Metric',
        required=True, key='units', bind='query-params',
    )
    units_query = '&amp;units=Imperial' if units == 'Imperial' else ''
    st.sidebar.markdown(
        f"""
        <nav class="tool-sidebar-nav" aria-label="Weather tools">
            <a class="tool-sidebar-link {point_active}" href="?tool=point{units_query}" target="_self">Point Forecast</a>
            <a class="tool-sidebar-link {route_active}" href="?tool=route{units_query}" target="_self">Route Weather</a>
        </nav>
        """,
        unsafe_allow_html=True,
    )
    return (units or 'Metric').lower()


tool_key = selected_tool_key()
unit_system = render_sidebar_navigation(tool_key)
with st.sidebar:
    browser_location = get_browser_location()

if tool_key == 'route':
    render_route_weather_tool(unit_system, browser_location)
else:
    render_point_forecast_tool(unit_system, browser_location)
