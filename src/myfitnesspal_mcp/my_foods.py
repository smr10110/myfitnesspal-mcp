"""The account's own foods ("My Foods").

MFP's v2 API has no custom-food endpoints, but its web client manages them
through a cookie-authenticated BFF, which this session's cookie jar already
satisfies (approach from AdamWalt/myfitnesspal-mcp-python, MIT):

    GET    /api/auth/csrf                  -> {csrfToken}
    GET    /api/services/users/foods/mine  -> [food, ...]
    POST   /api/services/foods             -> [food] or {item: food}
    DELETE /api/services/foods/{id}        -> 204

Carbs: with country_code "NL" (EU-style labels) MFP reads `carbohydrates` as
NET carbs and reports total = carbs + fiber; omitted (US) it reads them as
total. Labels in Chile list total available carbs with fiber apart, the same
convention as "NL", so that is the default here.
"""

import json

from .mfp_web import ORIGIN, require_status

CSRF_URL = f"{ORIGIN}/api/auth/csrf"
MY_FOODS_URL = f"{ORIGIN}/api/services/users/foods/mine"
FOODS_URL = f"{ORIGIN}/api/services/foods"
DEFAULT_COUNTRY_CODE = "NL"

# tool argument -> MFP nutritional_contents key
NUTRIENT_KEYS = {
    "protein": "protein",
    "carbs": "carbohydrates",
    "fat": "fat",
    "fiber": "fiber",
    "sugar": "sugar",
    "sodium": "sodium",
    "saturated_fat": "saturated_fat",
    "cholesterol": "cholesterol",
}


def _web_headers(csrf: str | None = None, json_body: bool = False) -> dict:
    headers = {"Accept": "application/json"}
    if json_body:
        headers["Content-Type"] = "application/json"
    if csrf:
        headers["x-csrf-token"] = csrf
    return headers


def _error_detail(resp) -> str:
    try:
        body = resp.json()
    except Exception:
        return ""
    if not isinstance(body, dict):
        return ""
    return str(
        body.get("error_description")
        or (body.get("error_details") or {}).get("item_error")
        or body.get("error")
        or ""
    )


def refused(action: str, resp) -> RuntimeError:
    detail = _error_detail(resp)
    return RuntimeError(
        f"MyFitnessPal refused to {action} (HTTP {resp.status_code})"
        + (f": {detail}" if detail else "")
    )


def _csrf(client) -> str:
    resp = client.session.get(CSRF_URL, headers=_web_headers())
    require_status(resp, "/api/auth/csrf", (200,))
    token = (resp.json() or {}).get("csrfToken")
    if not token:
        raise RuntimeError("couldn't read the MyFitnessPal csrf token")
    return token


def _serving_label(serving: dict) -> str | None:
    value, unit = serving.get("value"), serving.get("unit")
    if value is None and not unit:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(part) for part in (value, unit) if part not in (None, ""))


def _food_view(food: dict) -> dict:
    nutrition = food.get("nutritional_contents") or {}
    servings = food.get("serving_sizes") or []
    return {
        "food_id": str(food.get("id")),
        "name": food.get("description"),
        "brand": food.get("brand_name"),
        "serving": _serving_label(servings[0]) if servings else None,
        "calories": (nutrition.get("energy") or {}).get("value"),
        "protein": nutrition.get("protein"),
        "carbs": nutrition.get("carbohydrates"),
        "fat": nutrition.get("fat"),
        "public": food.get("public"),
    }


def list_my_foods(client, search: str = "", limit: int = 50) -> dict:
    resp = client.session.get(
        MY_FOODS_URL, params={"search": search}, headers=_web_headers()
    )
    if resp.status_code != 200:
        raise refused("list your foods", resp)
    foods = [_food_view(food) for food in (resp.json() or [])]
    return {"search": search, "count": len(foods), "foods": foods[:limit]}


def _serving_sizes(amount: float, unit: str) -> list[dict]:
    # The primary serving plus the container wrapper MFP's own client sends.
    return [
        {
            "value": amount,
            "unit": unit,
            "nutrition_multiplier": 1,
            "gram_weight": 1,
            "fraction": False,
            "index": 0,
        },
        {
            "value": 1,
            "unit": f"container ({amount:g} {unit} ea.)",
            "nutrition_multiplier": 1,
            "gram_weight": 1,
            "fraction": False,
            "index": 1,
        },
    ]


def create_my_food(
    client,
    *,
    name: str,
    calories: float,
    brand: str | None = None,
    serving_amount: float = 1.0,
    serving_unit: str = "serving",
    nutrients: dict[str, float | None] | None = None,
    country_code: str = DEFAULT_COUNTRY_CODE,
) -> dict:
    """Create a private food whose values are per one serving_amount serving_unit."""
    if not name.strip():
        raise ValueError("name is required")
    if calories < 0 or serving_amount <= 0:
        raise ValueError("calories must be >= 0 and serving_amount > 0")
    contents: dict = {"energy": {"unit": "calories", "value": calories}, "grams": 1}
    for arg, value in (nutrients or {}).items():
        if value is None:
            continue
        if arg not in NUTRIENT_KEYS:
            raise ValueError(f"unknown nutrient {arg!r}")
        if value < 0:
            raise ValueError(f"{arg} must be >= 0")
        contents[NUTRIENT_KEYS[arg]] = value
    item = {
        "description": name.strip(),
        "brand_name": (brand or "Generic").strip(),
        # Never public: MFP refuses to delete a public food afterwards.
        "public": False,
        "type": "food",
        "country_code": country_code,
        "nutritional_contents": contents,
        "serving_sizes": _serving_sizes(serving_amount, serving_unit),
    }
    resp = client.session.post(
        FOODS_URL,
        headers=_web_headers(_csrf(client), json_body=True),
        data=json.dumps({"item": item}),
    )
    if resp.status_code not in (200, 201):
        raise refused("create the food", resp)
    body = resp.json()
    created = body[0] if isinstance(body, list) and body else body
    if isinstance(created, dict) and "item" in created:
        created = created["item"]
    food_id = created.get("id") if isinstance(created, dict) else None
    if not food_id:
        raise RuntimeError(
            "MyFitnessPal created the food but returned no id; check "
            "fitness_list_my_foods before creating it again"
        )
    return {"created": True, **_food_view(created)}


def delete_my_food(client, food_id: str) -> dict:
    resp = client.session.delete(
        f"{FOODS_URL}/{food_id}", headers=_web_headers(_csrf(client))
    )
    if resp.status_code not in (200, 204):
        raise refused(f"delete food {food_id}", resp)
    return {"deleted": True, "food_id": str(food_id)}
