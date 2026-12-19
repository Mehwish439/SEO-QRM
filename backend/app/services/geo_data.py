"""Static reference lists for the market location dropdowns: countries (ISO 3166-1 alpha-2), first-level regions for the countries
listed in ``REGIONS``, and major cities (suggestions only) for some regions. No external service is called.

These lists only fill dropdowns. Any city or region the owner types is accepted as typed, so a place missing here is never
blocked, and nothing here is ever used as a project's market unless the owner saves it.
"""
from __future__ import annotations

COUNTRIES: dict[str, str] = {
    "af": "Afghanistan", "al": "Albania", "dz": "Algeria", "ad": "Andorra", "ao": "Angola", "ag": "Antigua and Barbuda", "ar": "Argentina",
    "am": "Armenia", "au": "Australia", "at": "Austria", "az": "Azerbaijan", "bs": "Bahamas", "bh": "Bahrain", "bd": "Bangladesh",
    "bb": "Barbados", "by": "Belarus", "be": "Belgium", "bz": "Belize", "bj": "Benin", "bt": "Bhutan", "bo": "Bolivia",
    "ba": "Bosnia and Herzegovina", "bw": "Botswana", "br": "Brazil", "bn": "Brunei", "bg": "Bulgaria", "bf": "Burkina Faso",
    "bi": "Burundi", "cv": "Cabo Verde", "kh": "Cambodia", "cm": "Cameroon", "ca": "Canada", "cf": "Central African Republic", "td": "Chad",
    "cl": "Chile", "cn": "China", "co": "Colombia", "km": "Comoros", "cg": "Congo", "cd": "Congo (Democratic Republic)", "cr": "Costa Rica",
    "ci": "Côte d'Ivoire", "hr": "Croatia", "cu": "Cuba", "cy": "Cyprus", "cz": "Czechia", "dk": "Denmark", "dj": "Djibouti",
    "dm": "Dominica", "do": "Dominican Republic", "ec": "Ecuador", "eg": "Egypt", "sv": "El Salvador", "gq": "Equatorial Guinea",
    "er": "Eritrea", "ee": "Estonia", "sz": "Eswatini", "et": "Ethiopia", "fj": "Fiji", "fi": "Finland", "fr": "France", "ga": "Gabon",
    "gm": "Gambia", "ge": "Georgia", "de": "Germany", "gh": "Ghana", "gr": "Greece", "gd": "Grenada", "gt": "Guatemala", "gn": "Guinea",
    "gw": "Guinea-Bissau", "gy": "Guyana", "ht": "Haiti", "hn": "Honduras", "hk": "Hong Kong", "hu": "Hungary", "is": "Iceland",
    "in": "India", "id": "Indonesia", "ir": "Iran", "iq": "Iraq", "ie": "Ireland", "il": "Israel", "it": "Italy", "jm": "Jamaica",
    "jp": "Japan", "jo": "Jordan", "kz": "Kazakhstan", "ke": "Kenya", "ki": "Kiribati", "kw": "Kuwait", "kg": "Kyrgyzstan", "la": "Laos",
    "lv": "Latvia", "lb": "Lebanon", "ls": "Lesotho", "lr": "Liberia", "ly": "Libya", "li": "Liechtenstein", "lt": "Lithuania",
    "lu": "Luxembourg", "mo": "Macao", "mg": "Madagascar", "mw": "Malawi", "my": "Malaysia", "mv": "Maldives", "ml": "Mali", "mt": "Malta",
    "mh": "Marshall Islands", "mr": "Mauritania", "mu": "Mauritius", "mx": "Mexico", "fm": "Micronesia", "md": "Moldova", "mc": "Monaco",
    "mn": "Mongolia", "me": "Montenegro", "ma": "Morocco", "mz": "Mozambique", "mm": "Myanmar", "na": "Namibia", "nr": "Nauru",
    "np": "Nepal", "nl": "Netherlands", "nz": "New Zealand", "ni": "Nicaragua", "ne": "Niger", "ng": "Nigeria", "kp": "North Korea",
    "mk": "North Macedonia", "no": "Norway", "om": "Oman", "pk": "Pakistan", "pw": "Palau", "ps": "Palestine", "pa": "Panama",
    "pg": "Papua New Guinea", "py": "Paraguay", "pe": "Peru", "ph": "Philippines", "pl": "Poland", "pt": "Portugal", "pr": "Puerto Rico",
    "qa": "Qatar", "ro": "Romania", "ru": "Russia", "rw": "Rwanda", "kn": "Saint Kitts and Nevis", "lc": "Saint Lucia",
    "vc": "Saint Vincent and the Grenadines", "ws": "Samoa", "sm": "San Marino", "st": "Sao Tome and Principe", "sa": "Saudi Arabia",
    "sn": "Senegal", "rs": "Serbia", "sc": "Seychelles", "sl": "Sierra Leone", "sg": "Singapore", "sk": "Slovakia", "si": "Slovenia",
    "sb": "Solomon Islands", "so": "Somalia", "za": "South Africa", "kr": "South Korea", "ss": "South Sudan", "es": "Spain",
    "lk": "Sri Lanka", "sd": "Sudan", "sr": "Suriname", "se": "Sweden", "ch": "Switzerland", "sy": "Syria", "tw": "Taiwan",
    "tj": "Tajikistan", "tz": "Tanzania", "th": "Thailand", "tl": "Timor-Leste", "tg": "Togo", "to": "Tonga", "tt": "Trinidad and Tobago",
    "tn": "Tunisia", "tr": "Türkiye", "tm": "Turkmenistan", "tv": "Tuvalu", "ug": "Uganda", "ua": "Ukraine", "ae": "United Arab Emirates",
    "gb": "United Kingdom", "us": "United States", "uy": "Uruguay", "uz": "Uzbekistan", "vu": "Vanuatu", "va": "Vatican City",
    "ve": "Venezuela", "vn": "Vietnam", "ye": "Yemen", "zm": "Zambia", "zw": "Zimbabwe",
}

REGIONS: dict[str, dict[str, str]] = {
    "us": {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado", "CT": "Connecticut",
           "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
           "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
           "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska",
           "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
           "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
           "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
           "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming"},
    "ca": {"AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba", "NB": "New Brunswick", "NL": "Newfoundland and Labrador",
           "NS": "Nova Scotia", "NT": "Northwest Territories", "NU": "Nunavut", "ON": "Ontario", "PE": "Prince Edward Island", "QC": "Quebec",
           "SK": "Saskatchewan", "YT": "Yukon"},
    "au": {"ACT": "Australian Capital Territory", "NSW": "New South Wales", "NT": "Northern Territory", "QLD": "Queensland",
           "SA": "South Australia", "TAS": "Tasmania", "VIC": "Victoria", "WA": "Western Australia"},
    "gb": {"ENG": "England", "NIR": "Northern Ireland", "SCT": "Scotland", "WLS": "Wales"},
    "in": {"AP": "Andhra Pradesh", "AR": "Arunachal Pradesh", "AS": "Assam", "BR": "Bihar", "CT": "Chhattisgarh", "DL": "Delhi", "GA": "Goa",
           "GJ": "Gujarat", "HR": "Haryana", "HP": "Himachal Pradesh", "JH": "Jharkhand", "KA": "Karnataka", "KL": "Kerala",
           "MP": "Madhya Pradesh", "MH": "Maharashtra", "MN": "Manipur", "ML": "Meghalaya", "MZ": "Mizoram", "NL": "Nagaland", "OR": "Odisha",
           "PB": "Punjab", "RJ": "Rajasthan", "SK": "Sikkim", "TN": "Tamil Nadu", "TG": "Telangana", "TR": "Tripura", "UP": "Uttar Pradesh",
           "UT": "Uttarakhand", "WB": "West Bengal", "JK": "Jammu and Kashmir"},
    "pk": {"BA": "Balochistan", "GB": "Gilgit-Baltistan", "IS": "Islamabad Capital Territory", "KP": "Khyber Pakhtunkhwa", "PB": "Punjab",
           "SD": "Sindh", "JK": "Azad Jammu and Kashmir"},
    "ae": {"AZ": "Abu Dhabi", "AJ": "Ajman", "DU": "Dubai", "FU": "Fujairah", "RK": "Ras Al Khaimah", "SH": "Sharjah", "UQ": "Umm Al Quwain"},
}

# Major cities per region (suggestions for the city dropdown; any other city can be typed).
CITIES: dict[str, dict[str, list[str]]] = {
    "us": {
        "AL": ["Birmingham", "Montgomery", "Huntsville", "Mobile", "Tuscaloosa"], "AK": ["Anchorage", "Fairbanks", "Juneau"],
        "AZ": ["Phoenix", "Tucson", "Mesa", "Chandler", "Scottsdale", "Glendale", "Gilbert", "Tempe"],
        "AR": ["Little Rock", "Fort Smith", "Fayetteville", "Springdale"],
        "CA": ["Los Angeles", "San Diego", "San Jose", "San Francisco", "Fresno", "Sacramento", "Long Beach", "Oakland", "Bakersfield",
               "Anaheim", "Santa Ana", "Riverside", "Irvine"],
        "CO": ["Denver", "Colorado Springs", "Aurora", "Fort Collins", "Boulder"], "CT": ["Bridgeport", "New Haven", "Hartford", "Stamford"],
        "DE": ["Wilmington", "Dover", "Newark"], "DC": ["Washington"],
        "FL": ["Jacksonville", "Miami", "Tampa", "Orlando", "St. Petersburg", "Fort Lauderdale", "Tallahassee", "Hialeah"],
        "GA": ["Atlanta", "Augusta", "Columbus", "Savannah", "Athens"], "HI": ["Honolulu", "Hilo"], "ID": ["Boise", "Meridian", "Nampa"],
        "IL": ["Chicago", "Aurora", "Naperville", "Joliet", "Rockford", "Springfield", "Elgin", "Peoria", "Schaumburg", "Evanston",
               "Bloomingdale", "Oak Brook"],
        "IN": ["Indianapolis", "Fort Wayne", "Evansville", "South Bend", "Carmel"], "IA": ["Des Moines", "Cedar Rapids", "Davenport"],
        "KS": ["Wichita", "Overland Park", "Kansas City", "Topeka"], "KY": ["Louisville", "Lexington", "Bowling Green"],
        "LA": ["New Orleans", "Baton Rouge", "Shreveport", "Lafayette"], "ME": ["Portland", "Bangor"],
        "MD": ["Baltimore", "Columbia", "Germantown", "Silver Spring"], "MA": ["Boston", "Worcester", "Springfield", "Cambridge", "Lowell"],
        "MI": ["Detroit", "Grand Rapids", "Warren", "Ann Arbor", "Lansing"], "MN": ["Minneapolis", "Saint Paul", "Rochester", "Bloomington"],
        "MS": ["Jackson", "Gulfport", "Southaven"], "MO": ["Kansas City", "St. Louis", "Springfield", "Columbia"],
        "MT": ["Billings", "Missoula", "Bozeman"], "NE": ["Omaha", "Lincoln"], "NV": ["Las Vegas", "Henderson", "Reno"],
        "NH": ["Manchester", "Nashua", "Concord"], "NJ": ["Newark", "Jersey City", "Paterson", "Elizabeth", "Trenton"],
        "NM": ["Albuquerque", "Las Cruces", "Santa Fe"], "NY": ["New York", "Buffalo", "Rochester", "Yonkers", "Syracuse", "Albany"],
        "NC": ["Charlotte", "Raleigh", "Greensboro", "Durham", "Winston-Salem"], "ND": ["Fargo", "Bismarck"],
        "OH": ["Columbus", "Cleveland", "Cincinnati", "Toledo", "Akron", "Dayton"], "OK": ["Oklahoma City", "Tulsa", "Norman"],
        "OR": ["Portland", "Salem", "Eugene"], "PA": ["Philadelphia", "Pittsburgh", "Allentown", "Erie", "Harrisburg"],
        "RI": ["Providence", "Warwick"], "SC": ["Charleston", "Columbia", "Greenville"], "SD": ["Sioux Falls", "Rapid City"],
        "TN": ["Nashville", "Memphis", "Knoxville", "Chattanooga"],
        "TX": ["Houston", "San Antonio", "Dallas", "Austin", "Fort Worth", "El Paso", "Arlington", "Plano"],
        "UT": ["Salt Lake City", "West Valley City", "Provo"], "VT": ["Burlington"],
        "VA": ["Virginia Beach", "Norfolk", "Chesapeake", "Richmond", "Arlington"], "WA": ["Seattle", "Spokane", "Tacoma", "Vancouver", "Bellevue"],
        "WV": ["Charleston", "Huntington"], "WI": ["Milwaukee", "Madison", "Green Bay"], "WY": ["Cheyenne", "Casper"],
    },
    "ca": {
        "AB": ["Calgary", "Edmonton", "Red Deer", "Lethbridge"], "BC": ["Vancouver", "Surrey", "Burnaby", "Richmond", "Victoria", "Kelowna"],
        "MB": ["Winnipeg", "Brandon"], "NB": ["Moncton", "Saint John", "Fredericton"], "NL": ["St. John's"], "NS": ["Halifax"],
        "ON": ["Toronto", "Ottawa", "Mississauga", "Brampton", "Hamilton", "London", "Markham", "Vaughan", "Kitchener", "Windsor"],
        "PE": ["Charlottetown"], "QC": ["Montreal", "Quebec City", "Laval", "Gatineau"], "SK": ["Saskatoon", "Regina"],
        "NT": ["Yellowknife"], "NU": ["Iqaluit"], "YT": ["Whitehorse"],
    },
}

COVERAGE = {
    "city": "Selected city only",
    "city_surrounding": "City and surrounding areas",
    "state": "Entire state / region",
    "country": "Entire country",
    "custom": "Custom service areas",
}


def region_name(country: str | None, region: str | None) -> str | None:
    """The region's full name from its code (or the name as given)."""
    if not region:
        return None
    regs = REGIONS.get((country or "").lower(), {})
    return regs.get(region.upper()) or next((n for n in regs.values() if n.lower() == region.lower()), region)


def region_code(country: str | None, region: str | None) -> str | None:
    if not region:
        return None
    regs = REGIONS.get((country or "").lower(), {})
    if region.upper() in regs:
        return region.upper()
    return next((c for c, n in regs.items() if n.lower() == region.lower()), None)


def city_region(country: str | None, city: str | None) -> list[str]:
    """Region codes whose city list names ``city`` (several when the name is shared, e.g. Springfield)."""
    c = (city or "").strip().lower()
    return [r for r, cities in CITIES.get((country or "").lower(), {}).items() if any(x.lower() == c for x in cities)]


def options(country: str | None = None, region: str | None = None) -> dict:
    cc = (country or "").lower()
    rc = region_code(cc, region) if region else None
    return {"countries": [{"code": k, "name": v} for k, v in sorted(COUNTRIES.items(), key=lambda kv: kv[1])],
            "regions": [{"code": k, "name": v} for k, v in sorted(REGIONS.get(cc, {}).items(), key=lambda kv: kv[1])],
            "cities": sorted(CITIES.get(cc, {}).get(rc or "", [])) if rc else [],
            "coverage": [{"code": k, "name": v} for k, v in COVERAGE.items()],
            "free_text": {"region": cc not in REGIONS, "city": True}}
