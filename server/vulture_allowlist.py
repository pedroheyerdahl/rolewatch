"""Names used indirectly or outside the server package scanned by Vulture."""
# ruff: noqa

# Pydantic reads these fields for validation, serialization and schema generation.
education
certifications
salary_target
avoid
avoid_required_duties
target_levels
preferred_employers
pay_period
required_languages
mandatory_duties
required_skills
preferred_skills

# LangGraph state keys are accessed by string.
input
screening_issues
model_calls

# The AI step digest resolves application_facts.ENGINE by name.
ENGINE

# Documented operator repair for reversing a merge.
unmerge_opening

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
