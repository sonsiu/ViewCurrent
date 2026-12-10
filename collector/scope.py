"""SQL predicates for the configured market filters."""


def excluded_countries(config):
    return {market["id"]: market.get("exclude_channel_countries", []) for market in config["markets"]}


def market_scope(countries, *, market, country, title="NULL"):
    """Filter known channel countries and Indic titles when country is unknown."""
    clauses = []
    params = []
    for market_id, excluded in countries.items():
        if not excluded:
            continue
        placeholders = ",".join("?" for _ in excluded)
        clauses.append(
            f"({market} <> ? OR CASE WHEN {country} IS NULL "
            f"THEN COALESCE({title}, '') NOT GLOB ? ELSE {country} NOT IN ({placeholders}) END)"
        )
        params.extend((market_id, "*[\u0900-\u0dff]*", *excluded))
    return " AND ".join(clauses) or "1", tuple(params)


def video_scope(countries, *, country="c.country", own="0"):
    sql, params = market_scope(countries, market="v.market", country=country, title="v.title")
    return f"({own} = 1 OR ((v.lang_match = 1 OR v.lang_match IS NULL) AND {sql}))", params
