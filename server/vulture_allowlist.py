"""Names used indirectly or outside the server package scanned by Vulture."""
# ruff: noqa

# Pydantic reads these fields for validation, serialization and schema generation.
education
certifications
avoid
avoid_required_duties
target_levels
pay_period

# Operators run these by hand: reverse a wrong merge, train a newer text dictionary.
unmerge_opening
train

# LangGraph state keys are accessed by string.
input
screening_issues
model_calls

# The AI step digest resolves application_facts.ENGINE and description_facts.LOCATION_ENDPOINT by name.
ENGINE
LOCATION_ENDPOINT

# urllib dispatches to these handlers and supplies the redirect arguments.
_.redirect_request
fp
newurl
_.http_open
_.https_open
# http.client uses this hook when opening a connection.
_._create_connection

# HTMLParser dispatches to these callbacks.
handle_starttag
handle_endtag
handle_data
