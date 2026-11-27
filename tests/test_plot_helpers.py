import ast
import base64
from html import escape
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from meteopy.utils.units import display_measurement, weather_for_display


ROOT = Path(__file__).resolve().parents[1]


class PlotHelperTests(unittest.TestCase):
    def test_value_box_hover_uses_colored_number_labels_across_subplots(self):
        apply_value_box_hover = self._load_function(
            "apply_value_box_hover",
            {"hover_value_with_unit": self._load_function("hover_value_with_unit")},
        )
        figure = make_subplots(rows=2, cols=1, shared_xaxes=True)
        figure.add_trace(go.Scatter(
            x=["2026-09-07 13:00"], y=[79], name="Temperature"),
            row=1, col=1)
        figure.add_trace(go.Scatter(
            x=["2026-09-07 13:00"], y=[67], name="Dewpoint"),
            row=2, col=1)
        figure.update_yaxes(ticksuffix="°F")

        apply_value_box_hover(figure)

        self.assertEqual("x", figure.layout.hovermode)
        self.assertEqual("axis", figure.layout.hoversubplots)
        self.assertEqual(-1, figure.layout.spikedistance)
        self.assertEqual(
            "rgba(0,0,0,0)", figure.layout.hoverlabel.bgcolor)
        self.assertEqual(
            "rgba(0,0,0,0)", figure.layout.hoverlabel.bordercolor)
        self.assertEqual(
            "rgba(0,0,0,0)", figure.layout.hoverlabel.font.color)
        self.assertFalse(figure.layout.hoverlabel.showarrow)
        for axis in (figure.layout.xaxis, figure.layout.xaxis2):
            self.assertTrue(axis.showspikes)
            self.assertEqual("across", axis.spikemode)
        self.assertEqual(
            "%{y:.2~f} °F<extra></extra>", figure.data[0].hovertemplate)
        self.assertEqual("#b91c1c", figure.data[0].hoverlabel.bgcolor)
        self.assertEqual("#4d7c0f", figure.data[1].hoverlabel.bgcolor)

    def test_hover_time_label_shows_short_weekday_and_is_not_duplicated(self):
        add_hover_time_label = self._load_function(
            "add_hover_time_label", {"go": go})
        figure = make_subplots(rows=2, cols=1, shared_xaxes=True)

        add_hover_time_label(
            figure,
            ["2026-09-07 12:00", "2026-09-07 13:00"],
            [77, 82, 65, 67],
        )
        add_hover_time_label(
            figure,
            ["2026-09-07 12:00", "2026-09-07 13:00"],
            [77, 82, 65, 67],
        )

        self.assertEqual(1, len(figure.data))
        time_trace = figure.data[0]
        self.assertEqual("forecast-hover-time", time_trace.meta)
        self.assertIn("%a", time_trace.hovertemplate)
        self.assertIn("%-I%p", time_trace.hovertemplate)

    def test_daily_cards_follow_calendar_days_on_the_shared_axis(self):
        add_daily_forecast_header = self._load_function(
            "add_daily_forecast_header",
            {
                "FORECAST_HEADER_HEIGHT": 118,
                "display_measurement": display_measurement,
                "daily_forecast_range": self._load_function("daily_forecast_range"),
                "daily_weather_symbol": self._load_function("daily_weather_symbol"),
                "daily_weather_card_image": self._load_function(
                    "daily_weather_card_image", {"base64": base64, "escape": escape}
                ),
                "weather_icon_data_uri": self._load_function(
                    "weather_icon_data_uri",
                    {"base64": base64, "WEATHER_ICON_DIR": ROOT / "assets" / "weather"},
                ),
            },
        )
        figure = make_subplots(rows=2, cols=1, shared_xaxes=True)
        figure.update_layout(height=500, margin=dict(t=16, b=40))
        daily = pd.DataFrame({
            "time": ["2026-09-06", "2026-09-08", "invalid"],
            "weather_code": [0, 3, 0],
            "temperature_2m_max": [25, 20, 22],
            "temperature_2m_min": [19, 14, 15],
        })

        add_daily_forecast_header(
            figure, {"daily": daily, "daily_units": {"temperature_2m_max": "°C"}},
            unit_system="imperial",
        )

        first, second = figure.layout.images
        self.assertEqual(("x", "left", "paper"), (first.xref, first.xanchor, first.yref))
        self.assertEqual(pd.Timestamp("2026-09-06"), first.x)
        self.assertEqual(pd.Timestamp("2026-09-08"), second.x)
        self.assertEqual(86_400_000, first.sizex)
        self.assertAlmostEqual(1, first.y - first.sizey)
        self.assertEqual(500 - 16, figure.layout.height - figure.layout.margin.t)
        for axis in (figure.layout.xaxis, figure.layout.xaxis2):
            self.assertEqual(
                (pd.Timestamp("2026-09-06"), pd.Timestamp("2026-09-09")),
                axis.range,
            )
        svg = base64.b64decode(first.source.split(",", 1)[1]).decode("utf-8")
        self.assertIn("Sun 09/06", svg)
        self.assertIn("Sunny", svg)
        self.assertIn("77°F / 66°F", svg)

    def test_weather_display_converts_member_series_and_preserves_metric_values(self):
        metric = pd.DataFrame({
            "apparent_temperature_member01": [0.0, np.nan],
            "precipitation": [25.4, 0.0],
            "snowfall": [2.54, 0.0],
            "wind_speed_10m": [1.609344, 0.0],
            "surface_pressure": [1013.25, np.nan],
            "visibility": [1609.344, np.nan],
            "precipitation_probability": [100, 0],
        })

        shown, labels = weather_for_display(metric, {}, "imperial")

        self.assertEqual(32, shown.loc[0, "apparent_temperature_member01"])
        self.assertTrue(pd.isna(shown.loc[1, "apparent_temperature_member01"]))
        self.assertEqual("°F", labels["apparent_temperature"])
        self.assertAlmostEqual(1, shown.loc[0, "precipitation"])
        self.assertAlmostEqual(1, shown.loc[0, "snowfall"])
        self.assertAlmostEqual(1, shown.loc[0, "wind_speed_10m"])
        self.assertAlmostEqual(29.92, shown.loc[0, "surface_pressure"], places=2)
        self.assertAlmostEqual(1, shown.loc[0, "visibility"])
        self.assertEqual("mi", labels["visibility"])
        self.assertEqual(100, shown.loc[0, "precipitation_probability"])
        self.assertEqual(0, metric.loc[0, "apparent_temperature_member01"])
        self.assertEqual(2.54, metric.loc[0, "snowfall"])

    def test_historical_statistics_align_leap_day_and_use_plotted_totals(self):
        make_historical_plot = self._load_function(
            "make_historical_plot",
            {
                "go": go,
                "make_subplots": make_subplots,
                "make_percentile_band": self._load_function("make_percentile_band", {"go": go}),
                "weather_for_display": weather_for_display,
                "hover_value_with_unit": self._load_function("hover_value_with_unit"),
            },
        )
        daily = pd.DataFrame({
            "time": [
                "2019-02-26", "2019-02-28", "2020-02-26",
                "2020-02-28", "2020-02-29", "2026-02-28",
            ],
            "temperature_2m_max": [np.nan, 10, 8, 14, 99, 50],
            "precipitation_sum": [1, 1, 3, 1, 2, 80],
        })

        with patch.object(pd.Timestamp, "now", return_value=pd.Timestamp("2026-02-28", tz="UTC")):
            figure = make_historical_plot(
                {"daily": daily}, ["temperature_2m_max", "precipitation_sum"], start_month=3)

        temperature, precipitation = [
            trace for trace in figure.data if trace.name == "Historical mean"
        ]
        self.assertEqual(
            list(pd.to_datetime(["2000-02-26", "2000-02-28", "2000-02-29"])),
            list(temperature.x),
        )
        self.assertEqual([8, 12, 99], list(temperature.y))
        self.assertEqual([2, 3, 6], list(precipitation.y))
        self.assertEqual("historical", temperature.legendgroup)
        self.assertFalse(temperature.showlegend)

        temp_band, precip_band = [
            trace for trace in figure.data if trace.name == "Historical P10–P90"
        ]
        self.assertEqual(list(pd.date_range("2000-02-26", "2000-02-29")), list(temp_band.x))
        np.testing.assert_allclose(temp_band.y, [8, np.nan, 13.6, 99])
        np.testing.assert_allclose(temp_band.customdata[:, 0], [8, np.nan, 10.4, 99])
        np.testing.assert_array_equal(temp_band.customdata[:, 1], [1, 0, 2, 1])
        np.testing.assert_allclose(precip_band.y, [2.8, np.nan, 3.8, 6])
        np.testing.assert_allclose(precip_band.customdata[:, 0], [1.2, np.nan, 2.2, 6])
        self.assertEqual("historical_band", temp_band.legendgroup)
        self.assertFalse(temp_band.showlegend)
        self.assertIn("Seasons %{customdata[1]:.0f}", temp_band.hovertemplate)
        temp_fill, precip_fill = [trace for trace in figure.data if trace.fill == "toself"]
        start, end = pd.Timestamp("2000-02-28"), pd.Timestamp("2000-02-29")
        self.assertEqual([start, end, end, start, None], list(temp_fill.x))
        self.assertEqual("historical_band", temp_fill.legendgroup)
        self.assertEqual("historical_band", precip_fill.legendgroup)
        self.assertTrue(temp_fill.showlegend)
        self.assertFalse(precip_fill.showlegend)
        historical_year = next(
            trace for trace in figure.data
            if trace.showlegend and trace.legendgroup == "historical"
        )
        self.assertLess(historical_year.zorder, temp_fill.zorder)
        self.assertLess(temp_fill.zorder, temperature.zorder)
        self.assertEqual(3, sum(bool(trace.showlegend) for trace in figure.data))

    def test_ensemble_ranges_use_available_members_at_each_hour(self):
        make_ensemble_plot = self._load_function(
            "make_ensemble_plot",
            {
                "go": go,
                "make_subplots": make_subplots,
                "make_percentile_band": self._load_function("make_percentile_band", {"go": go}),
                "weather_for_display": weather_for_display,
                "display_measurement": display_measurement,
                "configure_forecast_hover": lambda *args: None,
                "add_daily_forecast_header": lambda *args: None,
                "FORECAST_PLOT_MARGIN_LEFT": 72,
                "FORECAST_PLOT_MARGIN_RIGHT": 24,
            },
        )
        times = pd.date_range("2026-11-27", periods=5, freq="h")
        hourly = pd.DataFrame({
            "time": times,
            "apparent_temperature": [0, 0, np.nan, 5, 3],
            "apparent_temperature_member01": [10, 4, np.nan, 15, 13],
            "apparent_temperature_member02": [20, np.nan, np.nan, 25, 23],
            "precipitation_member01": 25.4,
            "precipitation_probability_member01": 100.0,
            "wind_speed_10m_member01": 16.09344,
            "wind_gusts_10m_member01": 32.18688,
            "pressure_msl_member01": 1013.25,
        })
        figure = make_ensemble_plot(
            {"hourly": hourly}, {"daily": pd.DataFrame(), "current": {"time": times[1]}},
            unit_system="imperial",
        )

        means = {trace.yaxis: trace for trace in figure.data if trace.legendgroup == "ensemble_mean"}
        np.testing.assert_allclose(means["y"].y, [50, 35.6, np.nan, 59, 55.4])
        np.testing.assert_allclose(means["y5"].y, [1] * len(times))
        np.testing.assert_allclose(means["y7"].y, [10] * len(times))
        np.testing.assert_allclose(means["y9"].y, [20] * len(times))
        band_values = next(trace for trace in figure.data if trace.name == "Ensemble P10–P90")
        np.testing.assert_allclose(band_values.y, [64.4, 38.48, np.nan, 73.4, 69.8])
        np.testing.assert_allclose(band_values.customdata[:, 0], [35.6, 32.72, np.nan, 44.6, 41.0])
        np.testing.assert_array_equal(band_values.customdata[:, 1], [3, 2, 0, 3, 3])
        band = next(trace for trace in figure.data if trace.fill == "toself")
        self.assertEqual(list(times[:2]) + list(times[:2][::-1]) + [None], list(band.x[:5]))
        self.assertEqual(
            {"ensemble_members", "ensemble_band", "ensemble_mean"},
            {trace.legendgroup for trace in figure.data if trace.showlegend},
        )
        self.assertEqual("inHg", figure.layout.yaxis11.ticksuffix)

    def test_daily_weather_symbol_maps_wmo_conditions(self):
        daily_weather_symbol = self._load_function("daily_weather_symbol")

        expected = {
            0: ("sunny", "Sunny"),
            2: ("partly-cloudy", "Partly cloudy"),
            3: ("cloudy", "Cloudy"),
            45: ("fog", "Fog"),
            53: ("rain", "Drizzle"),
            63: ("rain", "Rain"),
            81: ("rain", "Showers"),
            73: ("snow", "Snow"),
            95: ("storm", "Thunderstorms"),
        }
        for code, symbol in expected.items():
            with self.subTest(code=code):
                self.assertEqual(symbol, daily_weather_symbol(code))

    def test_daily_weather_symbol_uses_wind_only_for_non_precipitation_days(self):
        daily_weather_symbol = self._load_function("daily_weather_symbol")

        self.assertEqual(
            ("windy", "Windy"),
            daily_weather_symbol(1, wind_speed=41, wind_gust=30),
        )
        self.assertEqual(
            ("rain", "Rain"),
            daily_weather_symbol(63, wind_speed=60, wind_gust=80),
        )

    def test_daily_forecast_range_uses_complete_calendar_days(self):
        daily_forecast_range = self._load_function("daily_forecast_range")
        daily = pd.DataFrame({
            "time": ["2026-09-06", "2026-09-07", "2026-09-08"],
        })

        self.assertEqual(
            [pd.Timestamp("2026-09-06"), pd.Timestamp("2026-09-09")],
            daily_forecast_range(daily),
        )

    def test_moving_average_preserves_series_length(self):
        moving_average = self._load_function("moving_average")

        for length in [1, 2, 3, 8]:
            values = list(range(length))
            smoothed = moving_average(values, 3)

            self.assertEqual(length, len(smoothed))
            self.assertFalse(np.isnan(smoothed).any())

    def test_route_precipitation_bins_groups_dense_samples_into_hours(self):
        route_precipitation_bins = self._load_function("route_precipitation_bins")
        route_hourly = pd.DataFrame(
            {
                "time": pd.to_datetime(
                    [
                        "2026-05-02 08:00",
                        "2026-05-02 08:15",
                        "2026-05-02 08:45",
                        "2026-05-02 09:10",
                    ]
                ),
                "rain": [1.0, 2.0, 3.0, 4.0],
            }
        )

        bins = route_precipitation_bins(route_hourly)

        self.assertEqual(
            [
                pd.Timestamp("2026-05-02 08:30"),
                pd.Timestamp("2026-05-02 09:30"),
            ],
            bins["time"].tolist(),
        )
        self.assertEqual([2.0, 4.0], bins["rain"].tolist())
        self.assertEqual([0.0, 0.0], bins["showers"].tolist())

    def test_clamp_date_respects_bounds(self):
        clamp_date = self._load_function("clamp_date")

        self.assertEqual(
            pd.Timestamp("2026-05-02").date(),
            clamp_date("2026-05-01", pd.Timestamp("2026-05-02").date(), pd.Timestamp("2026-05-10").date()),
        )
        self.assertEqual(
            pd.Timestamp("2026-05-10").date(),
            clamp_date("2026-05-15", pd.Timestamp("2026-05-02").date(), pd.Timestamp("2026-05-10").date()),
        )
        self.assertEqual(
            pd.Timestamp("2026-05-06").date(),
            clamp_date("2026-05-06", pd.Timestamp("2026-05-02").date(), pd.Timestamp("2026-05-10").date()),
        )

    @staticmethod
    def _load_function(name, extra_namespace=None):
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        function_node = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == name
        )
        module = ast.Module(body=[function_node], type_ignores=[])
        ast.fix_missing_locations(module)
        namespace = {"pd": pd, "np": np}
        if extra_namespace:
            namespace.update(extra_namespace)
        exec(compile(module, "main.py", "exec"), namespace)
        return namespace[name]


if __name__ == "__main__":
    unittest.main()
