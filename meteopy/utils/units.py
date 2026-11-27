KM_PER_MILE = 1.609344

IMPERIAL_CONVERSIONS = {
    '°C': ('°F', 9 / 5, 32),
    'C': ('°F', 9 / 5, 32),
    'km/h': ('mph', 1 / KM_PER_MILE, 0),
    'km': ('mi', 1 / KM_PER_MILE, 0),
    'm': ('ft', 1 / 0.3048, 0),
    'mm': ('in', 1 / 25.4, 0),
    'cm': ('in', 1 / 2.54, 0),
    'hPa': ('inHg', 1 / 33.8638866667, 0),
}

METRIC_WEATHER_UNITS = {
    'temperature_2m': '°C',
    'temperature_2m_max': '°C',
    'temperature_2m_min': '°C',
    'apparent_temperature': '°C',
    'apparent_temperature_max': '°C',
    'apparent_temperature_min': '°C',
    'dew_point_2m': '°C',
    'wind_speed_10m': 'km/h',
    'wind_gusts_10m': 'km/h',
    'wind_speed_10m_max': 'km/h',
    'wind_gusts_10m_max': 'km/h',
    'pressure_msl': 'hPa',
    'surface_pressure': 'hPa',
    'cloud_cover': '%',
    'relative_humidity_2m': '%',
    'precipitation_probability': '%',
    'precipitation_probability_max': '%',
    'precipitation': 'mm',
    'precipitation_sum': 'mm',
    'rain': 'mm',
    'rain_sum': 'mm',
    'showers': 'mm',
    'showers_sum': 'mm',
    'snowfall': 'cm',
    'snowfall_sum': 'cm',
    'et0_fao_evapotranspiration': 'mm',
    'distance_km': 'km',
    'elevation': 'm',
    'visibility': 'm',
}


def display_measurement(value, source_unit, unit_system):
    if unit_system != 'imperial' or source_unit not in IMPERIAL_CONVERSIONS:
        return value, source_unit
    unit, scale, offset = IMPERIAL_CONVERSIONS[source_unit]
    return (None if value is None else value * scale + offset), unit


def weather_for_display(data, units, unit_system):
    source_units = {**METRIC_WEATHER_UNITS, **units}
    display_units = {
        field: display_measurement(None, unit, unit_system)[1]
        for field, unit in source_units.items()
    }
    display = data.copy(deep=False)
    if unit_system == 'imperial':
        for field in data:
            # Ensemble members can share the base variable's metadata.
            base_field = field.partition('_member')[0]
            unit = source_units.get(field, source_units.get(base_field))
            if unit not in IMPERIAL_CONVERSIONS:
                continue
            values = data[field]
            if base_field == 'visibility' and unit == 'm':
                values, unit = values / 1000, 'km'
            display[field], display_units[field] = display_measurement(
                values, unit, unit_system)
    return display, display_units
