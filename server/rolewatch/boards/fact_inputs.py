"""Publisher fields that define an index version, independent of what the reader can infer from them."""

POSTING_VERSION_FIELDS = ("key", "title", "company", "url", "application_url", "description")


def fields(names, **nested):
    return dict.fromkeys(names.split()) | nested


LABELS = fields("place_labels workplaceType")
POSTAL = fields("addressLocality addressRegion", addressCountry=fields("name"))
JOB_POSTING = fields("", jobPosting=fields(
    "jobLocationType employmentType",
    jobLocation=fields("name", address=POSTAL),
    applicantLocationRequirements=fields("name @id"),
    baseSalary=fields("currency", value=fields("minValue maxValue value unitText")),
))
ASHBY_ADDRESS = fields("addressCountry", postalAddress=fields("addressCountry"))
BREEZY_LOCATION = fields("name is_remote", country=fields("id name"))
BAMBOOHR_LOCATION = fields("city state province country addressCountry")
WORKDAY_COUNTRY = fields("alpha2Code descriptor")
WORKDAY = fields("", jobPostingInfo=fields(
    "location additionalLocations remoteType timeType", country=WORKDAY_COUNTRY,
    jobRequisitionLocation=fields("", country=WORKDAY_COUNTRY),
))

BOARD_INPUTS = {
    **dict.fromkeys(("codelitt", "taleo", "web", "extracted"), LABELS),
    **dict.fromkeys(("jsonld", "strider", "teamtailor", "agileengine", "howdy", "icims"), JOB_POSTING),
    "ashby": fields("location workplaceType isRemote employmentType", address=ASHBY_ADDRESS,
                    secondaryLocations=fields("location", address=ASHBY_ADDRESS),
                    compensation=fields("", compensationTiers=fields("title", components=fields(
                        "compensationType minValue maxValue currencyCode interval")))),
    "lever": fields("country workplaceType", categories=fields("location allLocations commitment"),
                    salaryRange=fields("min max currency interval")),
    "greenhouse": fields("", location=fields("name"), metadata=fields("name value"),
                         pay_input_ranges=fields("min_cents max_cents currency_type title")),
    "workable": fields("workplaceType telecommuting", locations=fields("city region country countryCode")),
    "breezy": fields("", locations=BREEZY_LOCATION, location=BREEZY_LOCATION),
    "smartrecruiters": fields("", customField=fields("fieldLabel valueLabel"), language=fields("code"),
                              location=fields("fullLocation city region country remote hybrid"),
                              typeOfEmployment=fields("label id")),
    "recruitee": fields("remote hybrid on_site employment_type_code", locations=fields("name country_code country"),
                        salary=fields("min max currency period")),
    "personio": fields("office additionalOffices employmentType timeType",
                       salaryInformation=fields("min max currencyCode type")),
    "pinpoint": fields("workplace_type employment_type compensation compensation_visible compensation_minimum compensation_maximum "
                       "compensation_currency compensation_frequency", location=fields("name")),
    "bamboohr": fields("locationType isRemote employmentStatusLabel", atsLocation=BAMBOOHR_LOCATION,
                       location=BAMBOOHR_LOCATION),
    "rippling": fields("workLocations employmentType", locations=fields("name countryCode country workplaceType"),
                       payRangeDetails=fields("rangeStart rangeEnd currency frequency location")),
    "oracle": fields("", requisition=fields("PrimaryLocation PrimaryLocationCountry WorkplaceType JobSchedule",
                                            secondaryLocations=fields("Name CountryCode"))),
    "jobtech": fields("", workplace_address=fields("city municipality region country")),
    "forem": fields("lieuxtravailregionnuts lieuxtravaillocalite lieuxtravailregion"),
    "successfactors": {},
}


def _project(value, shape):
    if shape is None:
        return value
    if isinstance(value, dict):
        return {key: _project(value[key], nested) for key, nested in shape.items() if key in value}
    if isinstance(value, list):
        return [_project(item, shape) for item in value]
    # Preserve malformed values and schema.org fields that may also be text or a number.
    return value


def board_inputs(kind, raw):
    if kind == "workday":
        shape = WORKDAY if isinstance(raw, dict) and "jobPostingInfo" in raw else LABELS
    else:
        shape = BOARD_INPUTS.get(kind, LABELS)
    return _project(raw, shape)
