from urllib.parse import urlencode

from models import City, Place, PlanRequest


def maps_search(query: str, place_id: str | None = None) -> str:
    params = {"api": "1", "query": query}
    if place_id:
        params["query_place_id"] = place_id
    return "https://www.google.com/maps/search/?" + urlencode(params)


DEMO_CITY = City(
    place_id="demo:bengaluru",
    name="Bengaluru",
    region="Karnataka",
    country_code="IN",
    source="demo",
)

DEMO_PLACES = (
    Place(
        place_id="demo:cubbon-park",
        name="Cubbon Park",
        address="Kasturba Road entrance, Bengaluru",
        category="park",
        maps_url=maps_search("Cubbon Park Kasturba Road entrance Bengaluru"),
        source="demo",
        saturday_hours=((6 * 60, 18 * 60),),
        price=(0, 0),
        currency="INR",
        visit_minutes=45,
        source_url="https://karnatakatourism.org/en/attractions/cubbon-park/",
    ),
    Place(
        place_id="demo:airlines-hotel",
        name="Airlines Hotel",
        address="4 State Bank of India Road, Shanthala Nagar, Bengaluru",
        category="food",
        maps_url=maps_search("Airlines Hotel 4 State Bank of India Road Bengaluru"),
        source="demo",
        saturday_hours=((8 * 60, 20 * 60),),
        price=(160, 350),
        currency="INR",
        visit_minutes=45,
        vegetarian=True,
        source_url="https://www.swiggy.com/city/bangalore/airlines-hotel-lavelle-road-central-bangalore-rest79234",
    ),
)


def demo_city_for(request: PlanRequest) -> City | None:
    name = request.city.casefold()
    region = request.region.casefold() if request.region else None
    if (
        request.country_code == "IN"
        and name in {"bangalore", "bengaluru", "bengalooru", "bangalore, karnataka", "bengaluru, karnataka"}
        and region in {None, "karnataka", "ka"}
    ):
        return DEMO_CITY
    return None


def demo_walk(previous: Place, following: Place) -> int | None:
    if previous.source == following.source == "demo" and previous.place_id != following.place_id:
        return 15
    return None
