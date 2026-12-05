import json, sys
out = sys.argv[1]
TS = {"type": "grafana-postgresql-datasource", "uid": "timescaledb"}
PROM = {"type": "prometheus", "uid": "prometheus"}

def grid(i, w=12, h=8, per_row=2, y0=0):
    return {"x": (i % per_row) * w, "y": y0 + (i // per_row) * h, "w": w, "h": h}

def sql_ts(pid, title, column, unit, pos, thresholds=None):
    p = {
        "id": pid, "type": "timeseries", "title": title, "datasource": TS, "gridPos": pos,
        "interval": "1s",  # never bucket finer than the data, or every bucket-with-a-gap breaks the line
        # Join over gaps < 3 s (jitter between buckets); longer gaps are real outages and stay visible.
        "fieldConfig": {"defaults": {"unit": unit, "custom": {"spanNulls": 3000, "lineWidth": 1}},
                        "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
        "targets": [{"refId": "A", "datasource": TS, "format": "time_series", "rawQuery": True, "editorMode": "code",
            "rawSql": (f"SELECT $__timeGroupAlias(time, $__interval), machine AS metric, avg({column}) AS value\n"
                       f"FROM telemetry\nWHERE $__timeFilter(time) AND machine IN ($machine)\n"
                       f"GROUP BY 1, 2\nORDER BY 1")}],
    }
    if thresholds:
        p["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": thresholds}
        p["fieldConfig"]["defaults"]["custom"]["thresholdsStyle"] = {"mode": "line+area"}
    return p

machine_var = {"name": "machine", "label": "Machine", "type": "query", "datasource": TS,
               "query": "SELECT DISTINCT machine FROM telemetry WHERE time > now() - interval '1 day' ORDER BY 1",
               "definition": "SELECT DISTINCT machine FROM telemetry WHERE time > now() - interval '1 day' ORDER BY 1",
               "multi": True, "includeAll": True, "current": {"selected": True, "text": "All", "value": "$__all"},
               "refresh": 2}

# ISO 10816 class II (medium machines) velocity zones: A/B boundary 1.12, B/C 2.8, C/D 7.1 mm/s
iso = [{"color": "green", "value": None}, {"color": "yellow", "value": 2.8}, {"color": "red", "value": 7.1}]
plant = {
    "uid": "plantpulse-plant", "title": "PlantPulse — Plant overview", "tags": ["plantpulse"],
    "timezone": "browser", "schemaVersion": 39, "refresh": "5s", "time": {"from": "now-15m", "to": "now"},
    "templating": {"list": [machine_var]},
    # Alarms from the detect service, drawn as shaded regions on every time-series panel.
    "annotations": {"list": [{
        "name": "Alarms", "enable": True, "iconColor": "red", "datasource": TS,
        "target": {"refId": "Anno", "datasource": TS, "format": "table", "rawQuery": True,
                   "editorMode": "code",
                   "rawSql": ("SELECT raised_at AS time, coalesce(ended_at, now()) AS timeend,\n"
                              "  machine || ': ' || signal || ' (' || detector || ')' AS text,\n"
                              "  detector AS tags\n"
                              "FROM anomalies\nWHERE $__timeFilter(raised_at) AND machine IN ($machine)")}}]},
    "panels": [
        sql_ts(1, "Temperature", "temperature_c", "celsius", grid(0)),
        sql_ts(2, "Vibration velocity RMS (ISO 10816 zones)", "vibration_mm_s", "suffix: mm/s", grid(1), iso),
        sql_ts(3, "Motor current", "current_a", "amp", grid(2)),
        sql_ts(4, "Speed", "speed_rpm", "rotrpm", grid(3)),
        {"id": 5, "type": "table", "title": "Latest reading and data quality (selected range)", "datasource": TS,
         "gridPos": {"x": 0, "y": 16, "w": 24, "h": 7},
         "targets": [{"refId": "A", "datasource": TS, "format": "table", "rawQuery": True, "editorMode": "code",
            "rawSql": ("SELECT machine,\n"
                       "  max(time) AS last_sample,\n"
                       "  count(*) AS readings,\n"
                       "  round(100.0 * count(*) FILTER (WHERE temperature_c IS NULL OR vibration_mm_s IS NULL\n"
                       "        OR current_a IS NULL OR speed_rpm IS NULL) / count(*), 2) AS pct_with_bad_sensor,\n"
                       "  round((percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM ingested_at - time)) * 1000)::numeric, 1) AS sample_to_db_p50_ms,\n"
                       "  round((percentile_cont(0.99) WITHIN GROUP (ORDER BY extract(epoch FROM ingested_at - time)) * 1000)::numeric, 1) AS sample_to_db_p99_ms\n"
                       "FROM telemetry\nWHERE $__timeFilter(time) AND machine IN ($machine)\nGROUP BY machine ORDER BY machine")}]},
        {"id": 6, "type": "table", "title": "Alarms (detect service)", "datasource": TS,
         "gridPos": {"x": 0, "y": 23, "w": 24, "h": 8},
         "targets": [{"refId": "A", "datasource": TS, "format": "table", "rawQuery": True, "editorMode": "code",
            "rawSql": ("SELECT raised_at, machine, signal, detector,\n"
                       "  CASE WHEN ended_at IS NULL THEN 'OPEN' ELSE 'cleared' END AS state,\n"
                       "  round(extract(epoch FROM coalesce(ended_at, now()) - started_at)) AS duration_s,\n"
                       "  round(peak_score::numeric, 1) AS peak_score\n"
                       "FROM anomalies\nWHERE $__timeFilter(raised_at) AND machine IN ($machine)\n"
                       "ORDER BY raised_at DESC LIMIT 200")}]},
    ],
}

def prom_ts(pid, title, exprs, unit, pos):
    return {"id": pid, "type": "timeseries", "title": title, "datasource": PROM, "gridPos": pos,
            "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
            "targets": [{"refId": chr(65 + i), "datasource": PROM, "expr": e, "legendFormat": l}
                        for i, (e, l) in enumerate(exprs)]}

def stat(pid, title, expr, unit, pos, thresholds):
    return {"id": pid, "type": "stat", "title": title, "datasource": PROM, "gridPos": pos,
            "fieldConfig": {"defaults": {"unit": unit, "thresholds": {"mode": "absolute", "steps": thresholds}},
                            "overrides": []},
            "options": {"colorMode": "background", "graphMode": "none", "reduceOptions": {"calcs": ["lastNotNull"]}},
            "targets": [{"refId": "A", "datasource": PROM, "expr": expr}]}

ok_if_1 = [{"color": "red", "value": None}, {"color": "green", "value": 1}]
zero_good = [{"color": "green", "value": None}, {"color": "red", "value": 1}]
pipeline = {
    "uid": "plantpulse-pipeline", "title": "PlantPulse — Pipeline health", "tags": ["plantpulse"],
    "timezone": "browser", "schemaVersion": 39, "refresh": "5s", "time": {"from": "now-15m", "to": "now"},
    "panels": [
        stat(1, "Devices up", "sum(plantpulse_device_up)", "short", {"x": 0, "y": 0, "w": 4, "h": 4},
             [{"color": "red", "value": None}, {"color": "green", "value": 3}]),
        stat(2, "Collector → broker", "plantpulse_mqtt_connected", "bool_on_off", {"x": 4, "y": 0, "w": 4, "h": 4}, ok_if_1),
        stat(3, "Ingest → broker", "plantingest_mqtt_connected", "bool_on_off", {"x": 8, "y": 0, "w": 4, "h": 4}, ok_if_1),
        stat(4, "Ingest → database", "plantingest_db_up", "bool_on_off", {"x": 12, "y": 0, "w": 4, "h": 4}, ok_if_1),
        stat(5, "Disk backlog (collector)", "plantpulse_buffer_records", "short", {"x": 16, "y": 0, "w": 4, "h": 4}, zero_good),
        stat(6, "Readings lost (total)", "sum(plantpulse_readings_dropped_total)", "short", {"x": 20, "y": 0, "w": 4, "h": 4}, zero_good),
        prom_ts(7, "Throughput", [
            ("sum(rate(plantpulse_polls_total{result=\"ok\"}[1m]))", "collector polls/s"),
            ("rate(plantpulse_mqtt_acked_total[1m])", "collector → broker acked/s"),
            ("rate(plantingest_rows_inserted_total[1m])", "rows inserted/s"),
            ("rate(plantingest_rows_duplicate_total[1m])", "duplicates skipped/s")], "ops", grid(0, y0=4)),
        prom_ts(8, "Latency: PLC sample → row in TimescaleDB", [
            ("histogram_quantile(0.5, sum by (le) (rate(plantingest_sample_to_db_seconds_bucket[1m])))", "p50"),
            ("histogram_quantile(0.99, sum by (le) (rate(plantingest_sample_to_db_seconds_bucket[1m])))", "p99")],
            "s", grid(1, y0=4)),
        prom_ts(9, "Store-and-forward", [
            ("plantpulse_buffer_records", "on disk"),
            ("rate(plantpulse_buffer_spilled_total[1m])", "spilled/s"),
            ("rate(plantpulse_buffer_replayed_total[1m])", "replayed/s"),
            ("plantpulse_mqtt_unacked", "awaiting PUBACK")], "short", grid(2, y0=4)),
        prom_ts(10, "Modbus poll round-trip", [
            ("histogram_quantile(0.5, sum by (le) (rate(plantpulse_poll_duration_seconds_bucket[1m])))", "p50"),
            ("histogram_quantile(0.99, sum by (le) (rate(plantpulse_poll_duration_seconds_bucket[1m])))", "p99")],
            "s", grid(3, y0=4)),
        prom_ts(11, "Ingest batches", [
            ("rate(plantingest_batch_rows_sum[1m]) / rate(plantingest_batch_rows_count[1m])", "avg rows/batch"),
            ("histogram_quantile(0.99, sum by (le) (rate(plantingest_flush_seconds_bucket[1m]))) * 1000", "p99 write ms"),
            ("plantingest_pending_rows", "pending rows")], "short", grid(4, y0=4)),
        prom_ts(12, "Errors", [
            ("sum by (device) (rate(plantpulse_polls_total{result=\"error\"}[1m]))", "poll errors/s {{device}}"),
            ("rate(plantpulse_poll_overruns_total[1m])", "poll overruns/s"),
            ("rate(plantingest_db_errors_total[1m])", "db write errors/s"),
            ("rate(plantingest_messages_invalid_total[1m])", "invalid messages/s")], "short", grid(5, y0=4)),
        prom_ts(13, "Anomaly detection", [
            ("sum by (detector) (plantdetect_alarms_open)", "open alarms {{detector}}"),
            ("sum by (detector) (increase(plantdetect_alarms_raised_total[5m]))", "raised in 5 min {{detector}}"),
            ("plantdetect_lag_seconds", "lag s (now - newest sample)")], "short", grid(6, y0=4)),
    ],
}
for name, d in (("plant-overview.json", plant), ("pipeline-health.json", pipeline)):
    json.dump(d, open(f"{out}/{name}", "w"), indent=2)
print("ok")
