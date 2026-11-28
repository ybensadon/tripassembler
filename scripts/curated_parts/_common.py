"""Small constructors for curated trip records. Not imported by the app."""
from urllib.parse import quote


def maps(name, city):
    query = quote(f"{name} {city}")
    return f"https://www.google.com/maps/search/?api=1&query={query}"


def hotel(name, area, why, price, city, url=None):
    if url:
        return {
            "name": name,
            "area": area,
            "why": why,
            "price_range": price,
            "url": url,
            "url_kind": "official",
        }
    return {
        "name": name,
        "area": area,
        "why": why,
        "price_range": price,
        "url": maps(name, city),
        "url_kind": "map",
    }


def stay_area(name, why):
    return {"name": name, "why": why}


def day(number, title, description, morning, afternoon, evening, tip, wiki=""):
    return {
        "day": number,
        "title": title,
        "description": description,
        "morning": morning,
        "afternoon": afternoon,
        "evening": evening,
        "activities": [morning, afternoon, evening],
        "tips": tip,
        "wiki_title": wiki,
    }


def sight(name, why, tip, wiki=""):
    return {"name": name, "why": why, "tip": tip, "wiki_title": wiki}


def route(name, detail, distance):
    return {"name": name, "detail": detail, "distance": distance}


def dish(name, where, note):
    return {"name": name, "where": where, "note": note}


def faq(question, answer):
    return {"question": question, "answer": answer}


def stop(name, city, country, wiki=""):
    return {"name": name, "city": city, "country": country, "wiki_title": wiki}


def budget(lodging, daily):
    return {"lodging_per_night": lodging, "per_day_total": daily}


def trip(
    slug, title, location, summary, who, best_time, nights, hook, constraints,
    neighborhoods, hotels, itinerary, attractions, scenic_routes, transport,
    food, tips, faqs, map_places, lodging, daily, budget_notes,
):
    return {
        "slug": slug,
        "title": title,
        "location": location,
        "summary": summary,
        "who": who,
        "best_time": best_time,
        "nights": nights,
        "length_label": f"{nights} nights",
        "hook": hook,
        "budget": budget(lodging, daily),
        "constraints": constraints,
        "neighborhoods": neighborhoods,
        "hotels": hotels,
        "itinerary": itinerary,
        "attractions": attractions,
        "scenic_routes": scenic_routes,
        "transport": transport,
        "food": food,
        "tips": tips,
        "faqs": faqs,
        "map_places": map_places,
        "budget_notes": budget_notes,
    }
