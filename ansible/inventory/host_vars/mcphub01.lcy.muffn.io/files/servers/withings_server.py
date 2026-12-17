# /// script
# requires-python = ">=3.13"
# dependencies = [
#   "mcp==2.2.0",
#   "withings-mcp @ git+https://github.com/stefanocaronia/withings-mcp.git@3e11e3c2a49a04e96c9201633790ce9ddadc3cd0",
# ]
# ///
"""Expose workouts and additional Public API reads through the Withings MCP server."""

from datetime import datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from withings_mcp.measures import decode_group
from withings_mcp.server import _call, _date_range, _local_timestamp, _local_tz, get_client, run, server

WEIGHT_TYPES = {
    1, 4, 5, 6, 8, 76, 77, 88, 91, 155, 167, 168, 169, 170,
    173, 174, 175, 196, 226, 227, 229,
}

RUN_CATEGORIES = {2, 307}
CATEGORIES = {
    1: "walking",
    2: "running",
    6: "cycling",
    17: "fitness",
    306: "indoor walking",
    307: "indoor running",
}
WORKOUT_FIELDS = {
    "calories": "active_calories_kcal",
    "distance": "distance_m",
    "manual_distance": "manual_distance_m",
    "manual_calories": "manual_calories_kcal",
    "intensity": "intensity",
    "manual_intensity": "manual_intensity",
    "elevation": "elevation_floors",
    "hr_average": "heart_rate_average_bpm",
    "hr_min": "heart_rate_min_bpm",
    "hr_max": "heart_rate_max_bpm",
    "hr_zone_0": "heart_rate_light_s",
    "hr_zone_1": "heart_rate_moderate_s",
    "hr_zone_2": "heart_rate_intense_s",
    "hr_zone_3": "heart_rate_maximal_s",
    "pause_duration": "pause_duration_s",
    "algo_pause_duration": "detected_pause_duration_s",
    "spo2_average": "spo2_average_pct",
    "core_body_temperature_avg": "core_body_temperature_average_C",
    "core_body_temperature_min": "core_body_temperature_min_C",
    "core_body_temperature_max": "core_body_temperature_max_C",
    "core_body_temperature_status": "core_body_temperature_status",
    "steps": "steps",
    "pool_laps": "pool_laps",
    "strokes": "strokes",
    "pool_length": "pool_length",
}

# The configured user.info, user.metrics and user.activity scopes. Each operation
# fixes the endpoint and action so callers can only perform documented data reads.
PUBLIC_READS = {
    "measurements": ("/measure", "getmeas", "startdate enddate lastupdate meastypes category offset"),
    "activity": ("/v2/measure", "getactivity", "startdateymd enddateymd lastupdate data_fields offset"),
    "intraday_activity": ("/v2/measure", "getintradayactivity", "startdate enddate data_fields offset"),
    "workouts": ("/v2/measure", "getworkouts", "startdateymd enddateymd lastupdate data_fields offset"),
    "sleep_summary": ("/v2/sleep", "getsummary", "startdateymd enddateymd lastupdate data_fields offset"),
    "sleep_detail": ("/v2/sleep", "get", "startdate enddate data_fields meastypes"),
    "heart_recordings": ("/v2/heart", "list", "startdate enddate offset"),
    "heart_signal": ("/v2/heart", "get", "signalid"),
    "stethoscope_recordings": ("/v2/stetho", "list", "startdate enddate offset"),
    "stethoscope_signal": ("/v2/stetho", "get", "signalid"),
    "goals": ("/v2/user", "getgoals", ""),
    "devices": ("/v2/user", "getdevice", ""),
}


@server.tool()
async def withings_weight(
    start_date: str | None = None,
    end_date: str | None = None,
    limit: Annotated[int, Field(ge=1, le=200)] = 20,
) -> dict:
    """Show full weight and body composition sessions, newest first, from the last year by default.

    Includes every field Withings supplies in matching sessions, such as fat
    percentage and mass, muscle, bone, water, visceral fat, segment measurements
    and other scale metrics. For other date ranges use YYYY-MM-DD. The total
    matched and truncated fields indicate whether to narrow the date range.
    """
    start, end = _date_range(start_date, end_date)
    if start_date is None:
        start = end - timedelta(days=365)
    rows, meta = await _call(
        get_client().call_pages(
            "/measure",
            "getmeas",
            "measuregrps",
            category=1,
            startdate=_local_timestamp(start, time.min),
            enddate=_local_timestamp(end, time.max),
        )
    )
    matches = [
        row for row in rows
        if any(measure["type"] in WEIGHT_TYPES for measure in row.get("measures", []))
    ]
    matches.sort(key=lambda row: row["date"], reverse=True)
    zone = ZoneInfo(meta["timezone"]) if meta.get("timezone") else _local_tz()
    sessions = [decode_group(row, zone) for row in matches[:limit]]
    return {
        "start_date": str(start),
        "end_date": str(end),
        "total_matched": len(matches),
        "truncated": len(matches) > len(sessions),
        "sessions": sessions,
    }


@server.tool()
async def withings_workouts(
    start_date: str | None = None,
    end_date: str | None = None,
    runs_only: bool = False,
    limit: Annotated[int, Field(ge=1, le=200)] = 50,
) -> dict:
    """List individual logged workout sessions, newest first, including runs and rides.

    Dates are YYYY-MM-DD and default to the last 30 days. Set runs_only to include
    outdoor and indoor runs. Each workout includes elapsed time and, when Withings
    provides them, distance, heart rate zones, steps, and calories. Use this tool for
    individual workouts and withings_activity for daily totals.
    """
    start, end = _date_range(start_date, end_date)
    rows, _ = await _call(
        get_client().call_pages(
            "/v2/measure",
            "getworkouts",
            "series",
            startdateymd=str(start),
            enddateymd=str(end),
            data_fields=",".join(WORKOUT_FIELDS),
        )
    )
    selected = [row for row in rows if not runs_only or row["category"] in RUN_CATEGORIES]
    selected.sort(key=lambda row: row["startdate"], reverse=True)
    workouts = []
    for row in selected[:limit]:
        category = row["category"]
        start_time = row["startdate"]
        end_time = row["enddate"]
        data = row.get("data") or {}
        workouts.append(
            {
                "category": CATEGORIES.get(category, f"Withings category {category}"),
                "category_id": category,
                "start": datetime.fromtimestamp(start_time).astimezone().isoformat(timespec="seconds"),
                "end": datetime.fromtimestamp(end_time).astimezone().isoformat(timespec="seconds"),
                "elapsed_duration_s": end_time - start_time,
                **{WORKOUT_FIELDS.get(key, key): value for key, value in data.items() if value is not None},
            }
        )
    return {
        "start_date": str(start),
        "end_date": str(end),
        "total_matched": len(selected),
        "truncated": len(selected) > len(workouts),
        "workouts": workouts,
    }


@server.tool()
async def withings_intraday_activity(
    start: datetime,
    end: datetime,
    fields: str | None = None,
    offset: int | None = None,
) -> dict:
    """Get timestamped activity samples for one workout or time window of up to 24 hours.

    Pass ISO 8601 start and end timestamps with offsets, for example from
    withings_workouts. Available fields include duration, distance, heart_rate,
    steps, calories, elevation, and other device-supported metrics. Omit fields
    for everything. Series keys are Unix seconds. Distances are interval metres
    and duration is in seconds. Any splits derived from these samples are estimates.
    Pass the returned offset if more is true.
    """
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ToolError("Start and end must include a UTC offset.")
    seconds = end.timestamp() - start.timestamp()
    if not 0 < seconds <= 86400:
        raise ToolError("Select a positive time window of at most 24 hours.")
    return await _call(
        get_client().call(
            "/v2/measure",
            "getintradayactivity",
            startdate=int(start.timestamp()),
            enddate=int(end.timestamp()),
            data_fields=fields,
            offset=offset,
        )
    )


@server.tool()
async def withings_health_data(
    operation: Literal[
        "measurements", "activity", "intraday_activity", "workouts", "sleep_summary",
        "sleep_detail", "heart_recordings", "heart_signal", "stethoscope_recordings",
        "stethoscope_signal", "goals", "devices",
    ],
    params: dict[str, str | int] | None = None,
) -> dict:
    """Read a page of Withings API data with original values and metadata.

    Use withings_weight for decoded scale measurements. This tool also exposes
    raw measurement types (meastypes; category 1 for readings and 2 for goals),
    additional sleep and activity fields, and heart or stethoscope recordings.
    For summary ranges use startdateymd/enddateymd in YYYY-MM-DD. For other
    ranges use startdate/enddate in Unix seconds. For signals use the signalid
    from their recording list. Specify data_fields as comma-separated API names
    when needed. Preserve the filters and pass the returned offset if more is true.
    Data availability depends on the user's device and API plan.
    """
    path, action, parameters = PUBLIC_READS[operation]
    params = params or {}
    unexpected = params.keys() - set(parameters.split())
    if unexpected:
        raise ToolError(f"Unsupported parameters for {operation}: {', '.join(sorted(unexpected))}.")
    return await _call(get_client().call(path, action, **params))


if __name__ == "__main__":
    run()
