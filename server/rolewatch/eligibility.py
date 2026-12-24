"""Apply the saved settings to a posting's facts.

Each rule checks one setting from the table in AI_WORKFLOWS.md section 2.2. `check` runs them in the table's
order, so the deciding criterion is the first one that applies.
"""
import json
import re
from dataclasses import dataclass
from functools import cache
from itertools import combinations
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, Field

from .boards.facts import PLACE_PIECE, located, names_mode
from .countries import COUNTRIES, country_code, folded, subdivision_country
from .criteria import NON_FUNNEL_OWNERS, SETTING_FACTS, SearchCriteria, employer_countries
from .description_facts import PERIOD_WORDS, names_currency
from .posting_facts import AUTHORIZATION_KINDS, WORK_ARRANGEMENTS, Claim, Fact, FactState, PostingFacts, RoleLevel, UnreadCause, own_quote
from .employer_names import employer_key

# Standard and daylight-saving offsets of every zone in each country, from the IANA zone table.
UTC_OFFSETS = json.loads(Path(__file__).with_name("utc_offsets.json").read_text())
# From the lowest to the highest.
ROLE_LEVELS = get_args(RoleLevel)
PERIODS_PER_YEAR = {"annual": 1, "monthly": 12}
# Causes after which a later stage can still read the fact.
PENDING_CAUSES = ("deferred", "not_run")
# A form that exists but was not read can still state what a setting needs. A board with no form reader has none.
FORM_UNREAD = (*PENDING_CAUSES, "read_failed")
RULE_FACTS = {rule: fields for rule, fields in SETTING_FACTS.values() if rule not in NON_FUNNEL_OWNERS}


class Settings(SearchCriteria):
    blocked_employers: list[str] = Field(default_factory=list)


class Unknown(BaseModel):
    criterion: str
    fact: str
    state: FactState
    unread_cause: UnreadCause | None = None
    disagreement: bool = False
    claims: list[Claim] = Field(default_factory=list)


class Check(BaseModel):
    outcome: Literal["excluded", "continue"]
    criterion: str | None = None
    evidence: list[Claim] = Field(default_factory=list)
    needs: dict[str, list[str]] = Field(default_factory=dict)
    unknowns: list[Unknown] = Field(default_factory=list)
    # The options that survive screening: no uncertain option, and no remote option that required attendance removes.
    work_options: list[Claim] = Field(default_factory=list)

    def work_location(self, settings):
        """The arrangement and evidence to show, preferring a place that admits this residence."""
        if not self.work_options:
            return None

        def rank(claim):
            area = claim.value.hiring_area or []
            return area == "anywhere" or settings.residence in area, bool(area)

        allowed = allowed_modes(settings)
        options = [claim for claim in self.work_options if claim.value.mode in allowed] or self.work_options
        chosen = max(options, key=rank)
        mode = chosen.value.mode
        if mode == "remote" and not chosen.value.hiring_area:
            remote = [claim for claim in options if claim.value.mode == mode]
            if places := supporting_places(remote, self.work_options):
                chosen = max(places, key=rank)
        return mode, chosen


# A rule returns the claims that exclude the posting, or the unknowns that leave its setting unresolved.
CLEAR = ((), ())


def check(facts: PostingFacts, settings: Settings,
          unconfirmed: dict[str, tuple[str, UnreadCause, list[Claim]]] | None = None) -> Check:
    """`unconfirmed` names the rules whose exclusion a source that failed to read could overturn, with that fact, the
    cause, and any work options the read reported without a quote to verify them. Such an exclusion stays an unknown,
    since a failed read is never evidence against a job, unless the posting is excluded with those options added too.

    Rules read only certain work options. An exclusion that uncertain options fitting the search would overturn is an
    unknown, so they keep the posting visible with a flag but never clear or label it."""
    unconfirmed = unconfirmed or {}
    facts, fitting = without_uncertain(facts, settings)
    options, _ = described_options(facts)

    @cache
    def excluded_anyway():
        unverified = [claim for _, _, claims in unconfirmed.values() for claim in claims]
        return bool(unverified) and check(
            with_options(facts, unique([*facts.work_options.claims, *fitting, *unverified])), settings,
            {name: unread for name, unread in unconfirmed.items() if not unread[2]}).outcome == "excluded"

    unknowns, needs = [], {}
    for rule in RULES:
        evidence, unresolved = rule(facts, settings)
        # Uncertain options that fit the search may also be where an unplaced worksite's job is worked from.
        if (evidence or any(unknown.unread_cause == "unplaced" for unknown in unresolved)) and fitting:
            overturned, widened = rule(with_options(facts, [*facts.work_options.claims, *fitting]), settings)
            if not overturned:
                # The rule as the uncertain options leave it decides the flag and what a later stage still has to read.
                evidence, unresolved = [], list(widened) or [
                    inconclusive(rule.__name__, "work_options", facts.work_options, fitting)]
        if evidence and (unread := unconfirmed.get(rule.__name__)) and not (unread[2] and excluded_anyway()):
            # The unknown keeps the evidence the failed read voided: a location it voids holds the job out unread.
            unknowns.append(Unknown(criterion=rule.__name__, fact=unread[0], state="unread", unread_cause=unread[1],
                                    claims=evidence))
            continue
        if evidence:
            return Check(outcome="excluded", criterion=rule.__name__, evidence=evidence, work_options=options)
        if unresolved:
            unknowns += unresolved
            if pending := [name for name in RULE_FACTS[rule.__name__]
                           if getattr(facts, name).unread_cause in PENDING_CAUSES]:
                needs[rule.__name__] = pending
    return Check(outcome="continue", needs=needs, unknowns=unknowns, work_options=options)


def without_uncertain(facts, settings):
    """The facts without uncertain options, and the uncertain options that could fit the search: the mode is allowed
    and the hiring area, when stated, holds the residence or no residence is saved."""
    allowed = allowed_modes(settings)

    def fits(option):
        area = option.hiring_area
        return (option.mode is None or option.mode in allowed) and (area in (None, "anywhere") or not settings.residence
                                           or settings.residence in area)

    claims = facts.work_options.claims
    certain = [claim for claim in claims if not claim.value.uncertain]
    return with_options(facts, certain), [claim for claim in claims if claim.value.uncertain and fits(claim.value)]


def with_options(facts, claims):
    return facts.model_copy(update={"work_options": facts.work_options.model_copy(update={"claims": claims})})


def gap(criterion, name, fact: Fact) -> Unknown:
    """The fact does not say what the setting needs."""
    return Unknown(criterion=criterion, fact=name, state="unread" if fact.unread_cause else "unstated",
                   unread_cause=fact.unread_cause)


def inconclusive(criterion, name, fact: Fact, claims, *, disagreement=False) -> Unknown:
    return Unknown(criterion=criterion, fact=name, state="stated", unread_cause=fact.unread_cause,
                   disagreement=disagreement, claims=claims)


def every_claim(criterion, name, fact: Fact, conflicts, *, alternatives=False):
    """Exclude only when every claim conflicts. Alternatives are options the posting offers side by side."""
    if not fact.claims:
        return [], [gap(criterion, name, fact)]
    against = [claim for claim in fact.claims if conflicts(claim.value)]
    if len(against) == len(fact.claims):
        return against, []
    if against and not alternatives:
        return [], [inconclusive(criterion, name, fact, fact.claims, disagreement=True)]
    return CLEAR


def blocked_employers(facts, settings):
    blocked = {employer_key(name) for name in settings.blocked_employers}
    if not blocked:
        return CLEAR
    return every_claim("blocked_employers", "employer", facts.employer, lambda name: employer_key(name) in blocked)


def excluded_posting_languages(facts, settings):
    if not (excluded := settings.excluded_posting_languages):
        return CLEAR
    return every_claim("excluded_posting_languages", "language", facts.language, lambda language: language in excluded)


def employment_types(facts, settings):
    if not (allowed := settings.employment_types):
        return CLEAR
    return every_claim("employment_types", "employment_types", facts.employment_types,
                       lambda kind: kind not in allowed, alternatives=True)


def applying_pay(facts, settings):
    """The ranges that apply to the candidate, and the yearly cap of each one in the saved currency."""
    # A range with no stated market is the posting's own range and applies to every candidate.
    applying = [claim for claim in facts.pay.claims
                if claim.value.market is None or settings.residence in claim.value.market]
    caps = [(claim, claim.value.maximum * PERIODS_PER_YEAR[claim.value.period]) for claim in applying
            if claim.value.currency == settings.pay_currency and claim.value.maximum
            and claim.value.period in PERIODS_PER_YEAR]
    return applying, caps


def currency_caps(caps):
    """The caps whose quote names the currency. A bare `$` may be a weaker dollar or peso, so its cap can only show
    that a range is below the minimum, never that it reaches it."""
    return [cap for claim, cap in caps if names_currency(claim.quote, claim.value.currency)]


def shown_period(claim):
    """The period to display. `check` trusts just the periods code verified."""
    named = [period for period, words in PERIOD_WORDS.items() if words.search(claim.quote)]
    return claim.value.period or (named[0] if len(named) == 1 else None)


def shown_pay(facts, settings):
    """The range the inbox shows: the span of the ranges that apply to the candidate, or of every range when none does,
    among those in the first one's currency and period. None when a range has an end the reader could not read."""
    claims = applying_pay(facts, settings)[0] or facts.pay.claims
    if not claims:
        return None
    currency, period = claims[0].value.currency, shown_period(claims[0])
    same = [claim for claim in claims if (claim.value.currency, shown_period(claim)) == (currency, period)]
    # Another number beside a lone amount may be the end that was not read, as in `$150–220K`.
    if any(not (claim.value.minimum and claim.value.maximum) and len(re.findall(r"\d[\d.,]*", claim.quote)) != 1
           for claim in same):
        return None
    low, high = ([getattr(claim.value, end) for claim in same] for end in ("minimum", "maximum"))
    # An open range leaves that end of the span open.
    span = {"minimum": float(min(low)) if all(low) else None, "maximum": float(max(high)) if all(high) else None}
    return {**span, "currency": currency, "period": period} if any(span.values()) else None


def salary_minimum(facts, settings):
    if not (settings.salary_minimum and settings.pay_currency):
        return CLEAR
    floor = settings.salary_minimum  # Saved yearly; pay_period only sets how the app shows it.
    pay = facts.pay
    if not pay.claims:
        return [], [gap("salary_minimum", "pay", pay)]
    applying, caps = applying_pay(facts, settings)
    below = [claim for claim, cap in caps if cap < floor and any(character.isdecimal() for character in claim.quote)]
    # A range from a source that is not read yet, or whose quote failed, may apply and reach the minimum.
    if applying and len(below) == len(applying) and not pay.unread_cause:
        return below, []
    if any(cap >= floor for cap in currency_caps(caps)):
        return CLEAR
    # Another market, another currency or period, or an open range: shown, and unverified.
    return [], [inconclusive("salary_minimum", "pay", pay, pay.claims)]


def pay_fit(facts, settings, excluded_on):
    """The card's pay label. `salary_minimum` decides whether a range reaches the saved minimum."""
    if excluded_on == "salary_minimum":
        return "below_minimum"
    if not (settings.pay_currency and currency_caps(applying_pay(facts, settings)[1])):
        return "unknown"
    if not settings.salary_minimum:
        return "preferred_currency"
    return "at_or_above_minimum" if salary_minimum(facts, settings) == CLEAR else "unknown"


def allowed_modes(settings):
    return settings.work_arrangements or list(WORK_ARRANGEMENTS)


def described_options(facts):
    """Option claims, and the requirements that remove the remote option."""
    # Only a stated office option can scope its own attendance. A form question is its own source.
    offices = [claim for claim in facts.work_options.claims
               if claim.value.mode in ("hybrid", "onsite") and not claim.value.uncertain]
    attendance = [claim for claim in facts.application_requirements.claims
                  if claim.value.kind == "onsite_attendance"
                  and not any(claim.source == office.source and (claim.quote in office.quote or office.quote in claim.quote)
                              for office in offices)]
    options = [claim for claim in facts.work_options.claims if not (attendance and claim.value.mode == "remote")]
    # A location whose mode no source states is a worksite of the posting's one stated office mode, as the board's
    # `Campinas` is beside the description's "Presencial • Campinas/SP". Beside a remote option it may say where that
    # option hires, which `locations` decides. An uncertain option may be no option at all, so it gives no mode.
    stated = {claim.value.mode for claim in options if claim.value.mode and not claim.value.uncertain}
    if len(stated) == 1 and "remote" not in stated:
        options = [claim if claim.value.mode or claim.value.mode_unread else claim.model_copy(
            update={"value": claim.value.model_copy(update={"mode": next(iter(stated))})}) for claim in options]
    return options, attendance


def site_bound(option):
    """An option whose hiring area is only the countries its own worksites are in."""
    return bool(option.worksite_countries) and (
        not option.hiring_area or isinstance(option.hiring_area, list)
        and set(option.hiring_area) <= set(option.worksite_countries))


def unplaced_site(option):
    """A worksite the board names in words no place rule reads, such as `PHL-Taguig City-CitiPlaza` could be: a place,
    not a mode in other words, since no word of it names a mode, but in no known country. A remote option's place
    words, as `World Wide` in `World Wide - Remote`, may say where it hires instead, so they are no worksite."""
    return option.mode != "remote" and bool(option.worksites) and option.hiring_area is None \
        and not option.worksite_countries and not option.uncertain and not any(map(names_mode, option.worksites))


def work_arrangements(facts, settings):
    allowed = allowed_modes(settings)
    if len(allowed) == len(WORK_ARRANGEMENTS):
        return CLEAR
    options, attendance = described_options(facts)
    remote_only = allowed == ["remote"]
    if any(claim.value.mode in allowed for claim in options):
        # Attendance that a source not read yet states removes the remote option, so a remote-only search waits for it.
        if remote_only and facts.application_requirements.unread_cause in FORM_UNREAD:
            return [], [gap("work_arrangements", "application_requirements", facts.application_requirements)]
        return CLEAR
    # A location whose mode no source states may be worked on-site or hybrid.
    unmoded = [claim for claim in options if not claim.value.mode]
    if unmoded and not remote_only:
        if {"hybrid", "onsite"} <= set(allowed):
            return CLEAR
        return [], [inconclusive("work_arrangements", "work_options", facts.work_options, unmoded)]
    # A posting that names worksites and never offers remote work has no remote option, wherever the worksites are,
    # even where no place rule reads them. A bare country says where, not how, and an area beside a site, as in
    # `Worldwide | London`, may be remote, so those keep the option open.
    # Repeating the country of a known worksite doesn't offer another way to work there.
    sites = {code for claim in unmoded if site_bound(claim.value) for code in claim.value.worksite_countries}
    open_ = [claim for claim in unmoded
             if claim.value.mode_unread or not (site_bound(claim.value) or unplaced_site(claim.value) or
                 isinstance(claim.value.hiring_area, list) and set(claim.value.hiring_area) <= sites)]
    if open_ and not attendance:
        return [], [inconclusive("work_arrangements", "work_options", facts.work_options, open_)]
    if options or remote_only and attendance:
        return options + (attendance if "remote" in allowed else []), []
    return [], [gap("work_arrangements", "work_options", facts.work_options)]


@dataclass
class Location:
    """What the claims say about where one work option can be worked from."""
    areas: list[Claim]
    ranges: list[Claim]
    implied: list[Claim]
    out_areas: list[Claim]
    out_ranges: list[Claim]
    out_implied: list[Claim]
    # The areas and ranges that admit the residence and share no place with any claim of the other kind.
    contradicted: list[Claim]
    # The board's worksites no place rule reads, which would say where the option is worked if they were read.
    unplaced: list[Claim]

    @property
    def stated_out(self):
        # Sources that state different areas or ranges rule the option out only when all of them do. A range narrows
        # an area it overlaps, as Pacific hours narrow `Americas`, but contradicts one it misses entirely: "based in
        # Brazil" beside "within the CET zone", or `India` beside UTC-4 to UTC-2, disagree, so neither rules it out.
        stated = (0 < len(self.out_areas) == len(self.areas)) or (0 < len(self.out_ranges) == len(self.ranges))
        return stated and not self.contradicted

    @property
    def disputed(self):
        return bool(self.out_areas or self.out_ranges) and not self.stated_out


def inside(country, utc_range):
    """A country that spans several zones is inside the range when any of its zones is."""
    offsets = UTC_OFFSETS.get(country)
    return offsets is None or any(utc_range[0] <= offset <= utc_range[1] for offset in offsets)


def supporting_places(group, options):
    """The posting's places that say where an option without one of its own is worked from. The board's place holds for
    a mode the description mentions, whatever mode the board gives that place: "Hybrid, Pune" beside "Flexible / Hybrid
    / Remote" is a job in India, not also a remote job without borders. An option the board itself lists, as `Remote`
    beside `Santiago`, one with its own site, one with a time-zone boundary and an uncertain one stay independent."""
    offices = {claim.quote for claim in options if claim.source == "board_field"
               and claim.value.mode in ("hybrid", "onsite") and claim.value.worksites}
    # A remote option read from the office's own label is the board's only when the label says so in words.
    listed = any(claim.source == "board_field" and claim.value.mode == "remote"
                 and (names_mode(claim.quote) or claim.quote not in offices) for claim in group)
    # A board city without a mode is only an office when the description says so on its own.
    office_sites = {site_city(site) for c in options if c.source == "description"
                    and c.value.mode in ("onsite", "hybrid") for site in c.value.worksites}
    places = []
    for claim in options:
        option = claim.value
        if not option.mode:
            if office_sites and option.worksites and all(site_city(site) in office_sites for site in option.worksites):
                continue
            if option.worksite_countries and not option.hiring_area:
                continue
            places.append(claim)
        elif claim.source != "board_field" or not option.worksites:
            continue
        elif option.mode != "remote" and not listed:
            places.append(claim)
        if not (option.worksite_countries if option.worksites else option.hiring_area):
            return []
    for claim in group:
        option = claim.value
        if option.located_utc_range or (option.uncertain and claim.source != "board_field"):
            return []
        # A named alternative site like São Paulo stays open even without a stated hiring area.
        if option.worksites and (option.mode != "remote" or claim.source == "board_field"
                                 or option.worksite_countries):
            return []
    return places


def locations(facts, settings) -> list[Location]:
    """One entry per allowed mode the posting describes. With none, one for the locations whose mode no source
    states, such as a bare `Singapore`: where the role can be worked from is the same whatever its mode."""
    options, _ = described_options(facts)
    allowed, home = allowed_modes(settings), settings.residence
    groups = {}
    for claim in options:
        if claim.value.mode in allowed:
            groups.setdefault(claim.value.mode, []).append(claim)
    unmoded = [claim for claim in options if not claim.value.mode]
    requirements = [claim for claim in facts.application_requirements.claims if claim.value.country]
    # A residency rule quoted from a passage that also states one option's hiring area, such as "Remote applicants
    # must live in the United States", belongs to that option and not to the whole posting, also when one quote holds
    # the other. Only the option's own statement counts: a posting-wide residency line it also cites for its hiring
    # area, such as "All applicants must reside in the United States", still restricts every option.
    scoped = [(claim.source, own_quote(claim.quote)) for claim in options
              if claim.value.mode and claim.value.hiring_area]
    # A question naming several countries accepts someone living in any of them.
    residency = [(claim, [other.value.country for other in requirements if other.value.kind == "residency"
                          and (other.source, other.ref, other.quote) == (claim.source, claim.ref, claim.quote)])
                 for claim in requirements if claim.value.kind == "residency"
                 and not any(source == claim.source and (claim.quote in quote or quote in claim.quote)
                             for source, quote in scoped)]
    # Where the form accepts applicants from narrows an area it overlaps: an ad open to "Latin America" whose form offers
    # only Argentina and Mexico hires in those two. One it misses entirely, as the US beside `LATAM`, contradicts it.
    form_only = [area for claim, area in residency if claim.source == "application_form" and home not in area]

    def admits(area):
        return (area == "anywhere" or home in area) and not any(
            area == "anywhere" or set(asked) & set(area) for asked in form_only)

    questions = [claim for claim in requirements if claim.value.kind in AUTHORIZATION_KINDS]
    # A location whose source states no mode can dispute the hiring area another source states for an option, as a
    # board's `Latin America` does beside a description's "USA Contractor / 100% Remote".
    disputing = [claim for claim in unmoded if claim.value.hiring_area]
    board = [claim for claim in unmoded if claim.source == "board_field"]
    permitted = {home, *settings.authorized}
    result = []
    for group in groups.values() or [unmoded]:
        if any(claim.value.hiring_area for claim in group):
            # Another site on the same board cannot contradict its explicit offer to work from home.
            named_here = any(claim.source == "board_field" and isinstance(claim.value.hiring_area, list)
                             and home in claim.value.hiring_area for claim in group)
            supporting = [claim for claim in disputing if not named_here or claim.source != "board_field"]
        else:
            supporting = supporting_places(group, options)
        group = unique([*group, *supporting])
        # A vacancy can hire across a region containing its listed city. Independent
        # restrictions still count, even if the evidence comes from a single label.
        regions = [set(c.value.hiring_area) for c in group if c.value.area_basis == "hiring"
                   and c.value.mode == "remote" and isinstance(c.value.hiring_area, list)]
        if regions:
            group = [c for c in group if not (
                c.value.mode in (None, "remote") and c.value.area_basis != "hiring" and site_bound(c.value)
                and c.value.hiring_area and any(set(c.value.hiring_area) < region for region in regions))]
        areas = [(claim, area) for claim in group
                 if (area := claim.value.hiring_area or office_countries(claim.value, options))]
        # An employer's openings for different countries can share one form, so its list of countries never opens an
        # area the opening itself leaves out.
        areas += [(claim, area) for claim, area in residency if not areas or len(area) == 1 or home not in area]
        ranges = [claim for claim in group if claim.value.located_utc_range]
        # A permission question cannot close a partial list of eligible locations.
        implied = [] if areas or any(c.value.area_basis == "partial" for c in group) else questions
        # Only an option known solely by worksites no rule places is unread. A claim that places it, or a remote
        # option, says something of where it is worked; one that only names an office mode, as "This is an onsite
        # role", or repeats the same unplaced site, as "an onsite role at JTC Summit", does not.
        # A board worksite left without a mode, as when the description offers both hybrid and onsite work, is a
        # worksite of an office group too, though no known country joins it to one.
        sites = group if any(claim.value.mode == "remote" for claim in group) else unique(
            [*group, *(claim for claim in board if unplaced_site(claim.value))])
        unplaced = [claim for claim in sites if claim.source == "board_field" and unplaced_site(claim.value)
                    and not office_countries(claim.value, options)]
        placing = any(claim.value.mode == "remote" or claim.value.hiring_area or claim.value.located_utc_range
                      or claim.value.worksite_countries or office_countries(claim.value, options) for claim in sites)
        result.append(Location(
            areas=[claim for claim, _ in areas], ranges=ranges, implied=implied,
            out_areas=[claim for claim, area in areas if not admits(area)],
            out_ranges=[claim for claim in ranges if not inside(home, claim.value.located_utc_range)],
            out_implied=[] if any(claim.value.country in permitted for claim in implied) else implied,
            contradicted=contradicted(home, areas, ranges),
            unplaced=[] if placing else unplaced,
        ))
    return result


def office_countries(option, options):
    """Where a hybrid or on-site option that states no hiring area is worked: the countries of its worksites, when
    every worksite reads in a known country. A site whose later parts name a country, state or province, as "Wrocław,
    Poland" or "Santa Clara, CA" do, reads by the board's place rules. A bare city reads only as the board places the same
    city, since the most populous city of a name, as Cuba's Santa Clara, is often the wrong one."""
    # An employer's list of offices can place an otherwise unqualified posting. It cannot
    # restrict a separately stated remote option.
    if option.mode != "remote" and option.worksite_countries:
        return option.worksite_countries
    if option.mode not in ("hybrid", "onsite") or not option.worksites:
        return None
    countries = []
    for site in option.worksites:
        city, *qualifiers = (piece.strip() for piece in PLACE_PIECE.split(site))
        if any(subdivision_country(piece) or country_code(piece) for piece in qualifiers):
            areas, _, reached, _ = located(site, None)
            found = areas or reached
        else:
            found = placed_sites(options).get(folded(city))
        if not found:
            return None
        countries += found
    return list(dict.fromkeys(countries))


def site_city(site):
    return folded(PLACE_PIECE.split(site, maxsplit=1)[0].strip())


def placed_sites(claims):
    """The board's worksites in known countries, by city, for a description that names only the city."""
    sites = {}
    for claim in claims:
        if claim.source == "board_field" and claim.value.worksite_countries:
            for site in claim.value.worksites:
                areas, _, reached, _ = located(site, None)
                # A city the board lists in several countries, as Cambridge in the US and the UK, is in each.
                sites.setdefault(site_city(site), []).extend(areas or reached)
    return sites


def contradicted(home, areas, ranges):
    """The claims that admit the residence and share no place with any claim of the other kind. `anywhere` overlaps
    every range, and so does an area none of whose countries has known zones. Countries with no zones, such as Bouvet
    Island in `LATAM`, are left out, or every region would overlap every range."""
    def overlap(area, utc_range):
        known = [] if area == "anywhere" else [country for country in area if country in UTC_OFFSETS]
        return not known or any(inside(country, utc_range) for country in known)

    if not (areas and ranges):
        return []
    return [*(claim for claim, area in areas if area != "anywhere" and home in area
              and not any(overlap(area, range_.value.located_utc_range) for range_ in ranges)),
            *(range_ for range_ in ranges if inside(home, range_.value.located_utc_range)
              and not any(overlap(area, range_.value.located_utc_range) for _, area in areas))]


def unique(claims):
    return list({id(claim): claim for claim in claims}.values())


def residence(facts, settings):
    if not settings.residence:
        return CLEAR
    places = locations(facts, settings)
    if all(place.stated_out for place in places):
        return unique(claim for place in places for claim in place.out_areas + place.out_ranges), []
    unknowns = []
    for place in places:
        if place.disputed:
            unknowns.append(inconclusive("residence", "work_options", facts.work_options,
                                         place.areas + place.ranges, disagreement=True))
        elif place.stated_out or place.out_implied:
            continue
        elif place.areas or place.implied:
            return CLEAR
        elif place.unplaced:
            # A worksite the posting names but no rule reads is a failed read, not a posting that leaves it open.
            unknowns.append(Unknown(criterion="residence", fact="work_options", state="unread",
                                    unread_cause="unplaced", claims=place.unplaced))
        else:
            unknowns.append(gap("residence", "work_options", facts.work_options))
    # An option open to the residence makes the job uncertain, not unread, whatever the unplaced worksites are.
    if any(unknown.unread_cause != "unplaced" for unknown in unknowns):
        unknowns = [unknown for unknown in unknowns if unknown.unread_cause != "unplaced"]
    return [], unknowns


def authorized(facts, settings):
    if not settings.residence:
        return CLEAR
    places = locations(facts, settings)
    if all(place.stated_out or place.out_implied for place in places):
        return unique(claim for place in places
                      for claim in place.out_areas + place.out_ranges + place.out_implied), []
    requirements = facts.application_requirements
    # A required citizenship holds wherever the role is worked. Only saved authorizations say whether it is held.
    citizenships = [claim for claim in requirements.claims if claim.value.kind == "citizenship" and claim.value.country
                    and claim.value.country not in {settings.residence, *settings.authorized}]
    if citizenships:
        if settings.authorized:
            return citizenships, []
        return [], [inconclusive("authorized", "application_requirements", requirements, citizenships)]
    unplaced = any(not place.areas and not place.implied for place in places)
    # A citizenship requirement that a source not read yet states can rule out a candidate who saved authorizations.
    if unplaced and requirements.unread_cause or settings.authorized and requirements.unread_cause in FORM_UNREAD:
        return [], [gap("authorized", "application_requirements", requirements)]
    return CLEAR


def exclude_local_payroll(facts, settings):
    if not settings.exclude_local_payroll:
        return CLEAR
    return every_claim("exclude_local_payroll", "local_payroll_only", facts.local_payroll_only, lambda only: only)


def employer_locations(facts, settings):
    if not settings.employer_locations:
        return CLEAR
    countries = employer_countries(settings.employer_locations)
    return every_claim("employer_locations", "employer_hq_country", facts.employer_hq_country,
                       lambda country: country not in countries)


def target_levels(facts, settings):
    """Exclude a stated level below the lowest wanted one. A posting that states no level is normal, not an open question."""
    if not settings.target_levels or not facts.role_level.claims:
        return CLEAR
    lowest = min(map(ROLE_LEVELS.index, settings.target_levels))
    return every_claim("target_levels", "role_level", facts.role_level,
                       lambda level: ROLE_LEVELS.index(level) < lowest, alternatives=True)


RULES = (blocked_employers, excluded_posting_languages, employment_types, salary_minimum, work_arrangements,
         residence, authorized, exclude_local_payroll, employer_locations, target_levels)


# Settings the location keys are computed against: every set of allowed work modes. A residence names a country.
MODE_SETS = tuple(modes for size in range(1, len(WORK_ARRANGEMENTS) + 1)
                  for modes in combinations(sorted(WORK_ARRANGEMENTS), size))
NO_RESIDENCE, OTHER_RESIDENCE = "-", "*"
INDEX_LOCATION_CRITERIA = (work_arrangements.__name__, residence.__name__)
LOCATION_CRITERIA = (*INDEX_LOCATION_CRITERIA, authorized.__name__)


def _key(modes, residence):
    return f"{'+'.join(sorted(modes))}:{residence}"


def search_keys(settings):
    """The location keys a search matches: its allowed modes with its residence, or with any country a posting's
    facts never name."""
    modes = allowed_modes(settings)
    if not settings.residence:
        return [_key(modes, NO_RESIDENCE)]
    return [_key(modes, settings.residence), _key(modes, OTHER_RESIDENCE)]


def _residences(facts):
    """The named countries and a representative of the remaining countries.

    The rules compare a residence only with the countries the facts name (offices included) and with stated UTC ranges, so one country
    the facts never name and no range holds decides for every such country."""
    options = facts.work_options.claims
    named = {country for claim in options for country in (
        *(claim.value.hiring_area if isinstance(claim.value.hiring_area, list) else ()),
        *(claim.value.worksite_countries or ()))}
    # Offices as the rules read them: a location no source gives a mode is a worksite of the one stated office mode.
    described, _ = described_options(facts)
    named |= {country for claim in described for country in office_countries(claim.value, described) or ()}
    named |= {claim.value.country for claim in facts.application_requirements.claims if claim.value.country}
    if ranges := [claim.value.located_utc_range for claim in options if claim.value.located_utc_range]:
        named |= {country for country in COUNTRIES["names"]
                  if country not in UTC_OFFSETS or any(inside(country, utc_range) for utc_range in ranges)}
    other = next((country for country in COUNTRIES["names"] if country not in named), None)
    return sorted(named), other


def location_keys(facts: PostingFacts) -> tuple[list[str] | None, list[str]]:
    """Derive both index filters from one check per search. Unknowns pass without the ranking boost.
    The index cannot read the form. Ignore its pending state, keeping any requirements already read.
    A wildcard means that the same decision also holds for every unnamed country."""
    if facts.application_requirements.unread_cause in FORM_UNREAD:
        requirements = facts.application_requirements.model_copy(update={"unread_cause": None})
        facts = facts.model_copy(update={"application_requirements": requirements})

    def decide(modes, residence):
        result = check(facts, Settings(work_arrangements=list(modes), residence=residence))
        kept = result.outcome == "continue" or result.criterion not in INDEX_LOCATION_CRITERIA
        certain = result.outcome == "continue" and not any(u.criterion in INDEX_LOCATION_CRITERIA for u in result.unknowns)
        return kept, certain

    named, other = _residences(facts)
    kept, confirmed, everywhere = [], [], True
    for modes in MODE_SETS:
        base = decide(modes, None)
        wildcard = decide(modes, other) if other else (False, False)
        countries = [] if all(wildcard) else [(country, decide(modes, country)) for country in named]
        everywhere &= base[0] and (wildcard[0] or not other and all(flags[0] for _, flags in countries))
        for index, keys in enumerate((kept, confirmed)):
            if base[index]:
                keys.append(_key(modes, NO_RESIDENCE))
            if wildcard[index]:
                keys.append(_key(modes, OTHER_RESIDENCE))
            else:
                keys.extend(_key(modes, country) for country, flags in countries if flags[index])
    return (None if everywhere else kept), confirmed
