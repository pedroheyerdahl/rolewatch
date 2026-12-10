"""Names vulture reports as unused that stay for now. CI fails on any new unused name.

Remove a line when its code goes. The dead functions are owned by cleanup phases
(see the cleanup audit ledger): criteria and screening_facts helpers by P2, opening_aliases by P14.
unmerge_opening is a kept operator tool. Pydantic fields, urllib handler hooks and
row attributes below are read by their frameworks, not by name.
"""
# ruff: noqa
education  # unused variable (rolewatch/api.py:177)
certifications  # unused variable (rolewatch/api.py:178)
salary_target  # unused variable (rolewatch/api.py:1470)
ENGINE  # unused variable (rolewatch/application_facts.py:19)
avoid  # unused variable (rolewatch/criteria.py:120)
avoid_required_duties  # unused variable (rolewatch/criteria.py:121)
target_levels  # unused variable (rolewatch/criteria.py:122)
preferred_employers  # unused variable (rolewatch/criteria.py:123)
pay_period  # unused variable (rolewatch/criteria.py:133)
allowed_work_arrangements  # unused function (rolewatch/criteria.py:183)
input  # unused variable (rolewatch/graph.py:150)
screening_issues  # unused variable (rolewatch/graph.py:156)
model_calls  # unused variable (rolewatch/graph.py:157)
_.autocommit  # unused attribute (rolewatch/index_cascade.py:196)
_.autocommit  # unused attribute (rolewatch/index_cascade.py:204)
opening_aliases  # unused function (rolewatch/index_store.py:1183)
unmerge_opening  # unused function (rolewatch/index_store.py:1555)
required_languages  # unused variable (rolewatch/posting_facts.py:113)
mandatory_duties  # unused variable (rolewatch/posting_facts.py:115)
required_skills  # unused variable (rolewatch/posting_facts.py:116)
preferred_skills  # unused variable (rolewatch/posting_facts.py:117)
education  # unused variable (rolewatch/resume.py:70)
certifications  # unused variable (rolewatch/resume.py:71)
education  # unused variable (rolewatch/resume.py:97)
certifications  # unused variable (rolewatch/resume.py:98)
quoted_annual_maximum  # unused function (rolewatch/screening_facts.py:122)
published_cap  # unused function (rolewatch/screening_facts.py:153)
_.redirect_request  # unused method (rolewatch/source_http.py:42)
fp  # unused variable (rolewatch/source_http.py:42)
newurl  # unused variable (rolewatch/source_http.py:42)
_._create_connection  # unused attribute (rolewatch/source_http.py:69)
_.http_open  # unused method (rolewatch/source_http.py:92)
_.https_open  # unused method (rolewatch/source_http.py:97)
STALE_AFTER  # unused variable (rolewatch/workday_feed.py:39)
