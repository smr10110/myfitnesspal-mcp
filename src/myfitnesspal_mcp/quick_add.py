"""Quick Add: raw calories and macros logged without a food.

MyFitnessPal's own Quick Add is a diary entry backed by a throwaway food, so
this does the same: create a private one-serving food, log it once through
the v2 diary API, then delete the food. The entry keeps its own nutrition.
"""

import json
from datetime import date

from . import diary, my_foods
from .food_logging import NothingLogged, UnverifiedAdd, _added_entries
from .mfp_web import api_headers, api_url, get_json

PREFIX = "Quick Add"


def _log_v2(client, day: date, meal: str, food_id: str) -> dict:
    """Log one serving of a food by its v2 id. The legacy /food/add that
    fitness_log_food uses needs ids from the search page, which a food
    created a moment ago may not have yet."""
    # The diary rejects an entry whose food version isn't the stored one,
    # so read it fresh.
    items = (get_json(client, f"{api_url(client, 'foods')}?ids={food_id}") or {}).get(
        "items"
    ) or []
    if not items:
        raise RuntimeError(f"MyFitnessPal has no food with id {food_id}")
    item = items[0]
    page = diary.diary_page(client, day)
    _, meal_name = diary.resolve_meal(page[0], meal)
    entry = {
        "type": "food_entry",
        "date": day.isoformat(),
        "meal_name": meal_name,
        "servings": 1.0,
        "food": {"id": str(item["id"]), "version": str(item["version"])},
        # The diary returns "Invalid Items" for any serving_size field beyond
        # these three (found by AdamWalt/myfitnesspal-mcp-python).
        "serving_size": {
            key: item["serving_sizes"][0][key]
            for key in ("value", "unit", "nutrition_multiplier")
        },
    }
    resp = client.session.post(
        api_url(client, "diary"),
        headers=api_headers(
            client,
            {"Content-Type": "application/json", "Accept": "application/json"},
        ),
        data=json.dumps({"items": [entry]}),
    )
    if resp.status_code not in (200, 201):
        raise my_foods.refused("add the Quick Add entry", resp)
    try:
        after, _ = diary.diary_page(client, day)
    except Exception as exc:
        raise UnverifiedAdd(
            f"MyFitnessPal accepted the Quick Add for {meal_name} on "
            f"{day.isoformat()}, but the diary could not be read back "
            f"({type(exc).__name__}). Check with fitness_get_day before "
            "adding it again.",
            day,
        ) from exc
    added = _added_entries(page[0], after)
    if not added:
        raise NothingLogged(
            f"MyFitnessPal accepted the Quick Add but no entry appeared on "
            f"{day.isoformat()}.",
            day,
        )
    return {"meal": meal_name, "added_entries": added}


def quick_add(
    client,
    day: date,
    meal: str,
    *,
    calories: float,
    protein: float | None = None,
    carbs: float | None = None,
    fat: float | None = None,
    description: str | None = None,
) -> dict:
    name = PREFIX + (f" - {description.strip()}" if description else "")
    created = my_foods.create_my_food(
        client,
        name=name,
        calories=calories,
        nutrients={"protein": protein, "carbs": carbs, "fat": fat},
    )
    food_id = created["food_id"]
    try:
        logged = _log_v2(client, day, meal, food_id)
    except Exception:
        # Even if the entry was added (UnverifiedAdd), deleting its backing
        # food is harmless; leaving it would clutter My Foods.
        _try_delete(client, food_id)
        raise
    cleanup = _try_delete(client, food_id)
    return {
        "logged": name,
        "calories": calories,
        "protein": protein,
        "carbs": carbs,
        "fat": fat,
        "date": day.isoformat(),
        **logged,
        **cleanup,
    }


def _try_delete(client, food_id: str) -> dict:
    try:
        my_foods.delete_my_food(client, food_id)
        return {}
    except Exception as exc:
        return {
            "cleanup_warning": (
                f"the entry was handled, but the temporary food {food_id} "
                f"was not removed ({exc}); delete it with fitness_delete_my_food"
            )
        }
