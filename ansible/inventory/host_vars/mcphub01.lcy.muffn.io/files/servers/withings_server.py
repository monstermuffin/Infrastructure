# /// script
# requires-python = ">=3.13"
# dependencies = [
#   "mcp==2.2.0",
#   "withings-mcp @ git+https://github.com/stefanocaronia/withings-mcp.git@3e11e3c2a49a04e96c9201633790ce9ddadc3cd0",
# ]
# ///
"""Add individual workout sessions to the pinned Withings MCP server."""

from datetime import datetime
from typing import Annotated

from pydantic import Field

from withings_mcp.server import _call, _date_range, get_client, run, server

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
    "elevation": "elevation_floors",
    "hr_average": "heart_rate_average_bpm",
    "hr_min": "heart_rate_min_bpm",
    "hr_max": "heart_rate_max_bpm",
    "pause_duration": "pause_duration_s",
    "steps": "steps",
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
    provides them, distance, heart rate, steps, and calories. Use this tool for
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
                **{label: data[key] for key, label in WORKOUT_FIELDS.items() if data.get(key) is not None},
            }
        )
    return {
        "start_date": str(start),
        "end_date": str(end),
        "total_matched": len(selected),
        "truncated": len(selected) > len(workouts),
        "workouts": workouts,
    }


if __name__ == "__main__":
    run()
