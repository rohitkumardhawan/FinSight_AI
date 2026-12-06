"""
FinSight AI — Shared Sector, Sub-Industry & Flagship Peer Taxonomy
==================================================================
Provides canonical sector/industry resolution and curated peer group definitions
so banks, IT services, energy, materials, and consumer leaders never collapse to
"General" or benchmark against unrelated industries.
"""

from typing import Dict, List, Optional, Tuple

_GENERIC_LABELS = {
    "",
    "general",
    "none",
    "null",
    "n/a",
    "na",
    "unknown",
    "indian equities",
    "nifty 50",
}

# Root symbol -> (sector, industry, display_name)
CANONICAL_COMPANIES: Dict[str, Tuple[str, str, str]] = {
    # Banking
    "HDFCBANK": ("Financial Services", "Banks - Regional", "HDFC Bank Limited"),
    "ICICIBANK": ("Financial Services", "Banks - Regional", "ICICI Bank Limited"),
    "SBIN": ("Financial Services", "Banks - Regional", "State Bank of India"),
    "KOTAKBANK": ("Financial Services", "Banks - Regional", "Kotak Mahindra Bank Limited"),
    "AXISBANK": ("Financial Services", "Banks - Regional", "Axis Bank Limited"),
    "INDUSINDBK": ("Financial Services", "Banks - Regional", "IndusInd Bank Limited"),
    "BANKBARODA": ("Financial Services", "Banks - Regional", "Bank of Baroda"),
    "PNB": ("Financial Services", "Banks - Regional", "Punjab National Bank"),
    "FEDERALBNK": ("Financial Services", "Banks - Regional", "The Federal Bank Limited"),
    "IDFCFIRSTB": ("Financial Services", "Banks - Regional", "IDFC First Bank Limited"),
    "AUBANK": ("Financial Services", "Banks - Regional", "AU Small Finance Bank Limited"),
    "BANDHANBNK": ("Financial Services", "Banks - Regional", "Bandhan Bank Limited"),
    "CANBK": ("Financial Services", "Banks - Regional", "Canara Bank"),
    "YESBANK": ("Financial Services", "Banks - Regional", "Yes Bank Limited"),
    "RBLBANK": ("Financial Services", "Banks - Regional", "RBL Bank Limited"),
    "UNIONBANK": ("Financial Services", "Banks - Regional", "Union Bank of India"),
    # Wealth & Asset Management
    "360ONE": ("Financial Services", "Asset Management", "360 ONE WAM Limited"),
    "HDFCAMC": ("Financial Services", "Asset Management", "HDFC Asset Management Company Limited"),
    "ANANDRATHI": ("Financial Services", "Asset Management", "Anand Rathi Wealth Limited"),
    "ABSLAMC": ("Financial Services", "Asset Management", "Aditya Birla Sun Life AMC Limited"),
    "NAM-INDIA": ("Financial Services", "Asset Management", "Nippon Life India Asset Management Limited"),
    "MOTILALOFS": ("Financial Services", "Asset Management", "Motilal Oswal Financial Services Limited"),
    "UTIAMC": ("Financial Services", "Asset Management", "UTI Asset Management Company Limited"),
    # NBFC / Credit & Insurance
    "BAJFINANCE": ("Financial Services", "Credit Services", "Bajaj Finance Limited"),
    "BAJAJFINSV": ("Financial Services", "Credit Services", "Bajaj Finserv Limited"),
    "JIOFIN": ("Financial Services", "Credit Services", "Jio Financial Services Limited"),
    "CHOLAFIN": ("Financial Services", "Credit Services", "Cholamandalam Investment and Finance Company Limited"),
    "SHRIRAMFIN": ("Financial Services", "Credit Services", "Shriram Finance Limited"),
    "MUTHOOTFIN": ("Financial Services", "Credit Services", "Muthoot Finance Limited"),
    "PFC": ("Financial Services", "Credit Services", "Power Finance Corporation Limited"),
    "RECLTD": ("Financial Services", "Credit Services", "REC Limited"),
    "SBILIFE": ("Financial Services", "Insurance - Life", "SBI Life Insurance Company Limited"),
    "HDFCLIFE": ("Financial Services", "Insurance - Life", "HDFC Life Insurance Company Limited"),
    "ICICIPRULI": ("Financial Services", "Insurance - Life", "ICICI Prudential Life Insurance Company Limited"),
    # IT Services
    "TCS": ("Technology", "Information Technology Services", "Tata Consultancy Services Limited"),
    "INFY": ("Technology", "Information Technology Services", "Infosys Limited"),
    "WIPRO": ("Technology", "Information Technology Services", "Wipro Limited"),
    "HCLTECH": ("Technology", "Information Technology Services", "HCL Technologies Limited"),
    "TECHM": ("Technology", "Information Technology Services", "Tech Mahindra Limited"),
    "LTIM": ("Technology", "Information Technology Services", "LTIMindtree Limited"),
    "PERSISTENT": ("Technology", "Information Technology Services", "Persistent Systems Limited"),
    "COFORGE": ("Technology", "Information Technology Services", "Coforge Limited"),
    "MPHASIS": ("Technology", "Information Technology Services", "Mphasis Limited"),
    "LTTS": ("Technology", "Information Technology Services", "L&T Technology Services Limited"),
    # Energy / Oil & Gas
    "RELIANCE": ("Energy", "Oil & Gas Integrated", "Reliance Industries Limited"),
    "ONGC": ("Energy", "Oil & Gas E&P", "Oil & Natural Gas Corporation Limited"),
    "IOC": ("Energy", "Oil & Gas Refining & Marketing", "Indian Oil Corporation Limited"),
    "BPCL": ("Energy", "Oil & Gas Refining & Marketing", "Bharat Petroleum Corporation Limited"),
    "HPCL": ("Energy", "Oil & Gas Refining & Marketing", "Hindustan Petroleum Corporation Limited"),
    "GAIL": ("Energy", "Oil & Gas Midstream", "GAIL (India) Limited"),
    "OIL": ("Energy", "Oil & Gas E&P", "Oil India Limited"),
    # Paints & Specialty Chemicals
    "ASIANPAINT": ("Basic Materials", "Specialty Chemicals", "Asian Paints Limited"),
    "BERGEPAINT": ("Basic Materials", "Specialty Chemicals", "Berger Paints India Limited"),
    "KANSAINER": ("Basic Materials", "Specialty Chemicals", "Kansai Nerolac Paints Limited"),
    "INDIGOPNTS": ("Basic Materials", "Specialty Chemicals", "Indigo Paints Limited"),
    "AKZOINDIA": ("Basic Materials", "Specialty Chemicals", "Akzo Nobel India Limited"),
    "PIDILITIND": ("Basic Materials", "Specialty Chemicals", "Pidilite Industries Limited"),
    "GRASIM": ("Basic Materials", "Specialty Chemicals", "Grasim Industries Limited"),
    "SRF": ("Basic Materials", "Specialty Chemicals", "SRF Limited"),
    "DEEPAKNTR": ("Basic Materials", "Specialty Chemicals", "Deepak Nitrite Limited"),
    # Industrial Minerals, Mining & Metals
    "20MICRONS": ("Basic Materials", "Other Industrial Metals & Mining", "20 Microns Limited"),
    "MOIL": ("Basic Materials", "Other Industrial Metals & Mining", "MOIL Limited"),
    "GMDC": ("Basic Materials", "Other Industrial Metals & Mining", "Gujarat Mineral Development Corporation Limited"),
    "ASHAPURMIN": ("Basic Materials", "Other Industrial Metals & Mining", "Ashapura Minechem Limited"),
    "NMDC": ("Basic Materials", "Other Industrial Metals & Mining", "NMDC Limited"),
    "VEDL": ("Basic Materials", "Other Industrial Metals & Mining", "Vedanta Limited"),
    "HINDZINC": ("Basic Materials", "Other Industrial Metals & Mining", "Hindustan Zinc Limited"),
    "COALINDIA": ("Basic Materials", "Thermal Coal", "Coal India Limited"),
    "TATASTEEL": ("Basic Materials", "Steel", "Tata Steel Limited"),
    "JSWSTEEL": ("Basic Materials", "Steel", "JSW Steel Limited"),
    "HINDALCO": ("Basic Materials", "Aluminum", "Hindalco Industries Limited"),
    "NATIONALUM": ("Basic Materials", "Aluminum", "National Aluminium Company Limited"),
    # FMCG
    "ITC": ("Consumer Defensive", "Tobacco", "ITC Limited"),
    "HINDUNILVR": ("Consumer Defensive", "Household & Personal Products", "Hindustan Unilever Limited"),
    "NESTLEIND": ("Consumer Defensive", "Packaged Foods", "Nestle India Limited"),
    "BRITANNIA": ("Consumer Defensive", "Packaged Foods", "Britannia Industries Limited"),
    "TATACONSUM": ("Consumer Defensive", "Packaged Foods", "Tata Consumer Products Limited"),
    "DABUR": ("Consumer Defensive", "Household & Personal Products", "Dabur India Limited"),
    "MARICO": ("Consumer Defensive", "Household & Personal Products", "Marico Limited"),
    "GODREJCP": ("Consumer Defensive", "Household & Personal Products", "Godrej Consumer Products Limited"),
    # Auto
    "MARUTI": ("Consumer Cyclical", "Auto Manufacturers", "Maruti Suzuki India Limited"),
    "M&M": ("Consumer Cyclical", "Auto Manufacturers", "Mahindra & Mahindra Limited"),
    "TATAMOTORS": ("Consumer Cyclical", "Auto Manufacturers", "Tata Motors Limited"),
    "TMPV": ("Consumer Cyclical", "Auto Manufacturers", "Tata Motors Passenger Vehicles Limited"),
    "BAJAJ-AUTO": ("Consumer Cyclical", "Auto Manufacturers", "Bajaj Auto Limited"),
    "EICHERMOT": ("Consumer Cyclical", "Auto Manufacturers", "Eicher Motors Limited"),
    "TVSMOTOR": ("Consumer Cyclical", "Auto Manufacturers", "TVS Motor Company Limited"),
    # Pharma
    "SUNPHARMA": ("Healthcare", "Drug Manufacturers - Specialty & Generic", "Sun Pharmaceutical Industries Limited"),
    "DRREDDY": ("Healthcare", "Drug Manufacturers - Specialty & Generic", "Dr. Reddy's Laboratories Limited"),
    "CIPLA": ("Healthcare", "Drug Manufacturers - Specialty & Generic", "Cipla Limited"),
    "DIVISLAB": ("Healthcare", "Drug Manufacturers - Specialty & Generic", "Divi's Laboratories Limited"),
    "LUPIN": ("Healthcare", "Drug Manufacturers - Specialty & Generic", "Lupin Limited"),
    "AUROPHARMA": ("Healthcare", "Drug Manufacturers - Specialty & Generic", "Aurobindo Pharma Limited"),
    "TORNTPHARM": ("Healthcare", "Drug Manufacturers - Specialty & Generic", "Torrent Pharmaceuticals Limited"),
    # Telecom / Industrials / Utilities
    "BHARTIARTL": ("Communication Services", "Telecom Services", "Bharti Airtel Limited"),
    "LT": ("Industrials", "Engineering & Construction", "Larsen & Toubro Limited"),
    "NTPC": ("Utilities", "Utilities - Regulated Electric", "NTPC Limited"),
    "POWERGRID": ("Utilities", "Utilities - Regulated Electric", "Power Grid Corporation of India Limited"),
    "ABB": ("Industrials", "Specialty Industrial Machinery", "ABB India Limited"),
    "SIEMENS": ("Industrials", "Specialty Industrial Machinery", "Siemens Limited"),
    "HAL": ("Industrials", "Aerospace & Defense", "Hindustan Aeronautics Limited"),
    "BEL": ("Industrials", "Aerospace & Defense", "Bharat Electronics Limited"),
}

# Granular peer sub-groups used identically for seeding, DB filtering, and sub-industry ranking
PEER_SUB_GROUPS: Dict[str, Dict[str, object]] = {
    "banks_regional": {
        "sector": "Financial Services",
        "industry": "Banks - Regional",
        "keywords": ("bank",),
        "peers": ["HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "KOTAKBANK.NS", "AXISBANK.NS", "INDUSINDBK.NS", "FEDERALBNK.NS", "IDFCFIRSTB.NS", "BANKBARODA.NS", "YESBANK.NS"],
    },
    "asset_management": {
        "sector": "Financial Services",
        "industry": "Asset Management",
        "keywords": ("asset management", "wealth", "amc"),
        "peers": ["360ONE.NS", "HDFCAMC.NS", "ANANDRATHI.NS", "ABSLAMC.NS", "NAM-INDIA.NS", "MOTILALOFS.NS", "ICICIAMC.NS", "UTIAMC.NS"],
    },
    "credit_services": {
        "sector": "Financial Services",
        "industry": "Credit Services",
        "keywords": ("credit services", "consumer finance", "nbfc", "housing finance", "finserv"),
        "peers": ["BAJFINANCE.NS", "BAJAJFINSV.NS", "JIOFIN.NS", "CHOLAFIN.NS", "SHRIRAMFIN.NS", "MUTHOOTFIN.NS", "PFC.NS", "RECLTD.NS"],
    },
    "it_services": {
        "sector": "Technology",
        "industry": "Information Technology Services",
        "keywords": ("information technology", "it services", "software", "consulting", "tech"),
        "peers": ["TCS.NS", "INFY.NS", "HCLTECH.NS", "WIPRO.NS", "TECHM.NS", "LTIM.NS", "PERSISTENT.NS", "COFORGE.NS"],
    },
    "oil_gas_energy": {
        "sector": "Energy",
        "industry": "Oil & Gas Integrated",
        "keywords": ("oil & gas", "oil and gas", "integrated oil", "refining", "petrochemical", "midstream", "e&p"),
        "peers": ["RELIANCE.NS", "ONGC.NS", "IOC.NS", "BPCL.NS", "HPCL.NS", "GAIL.NS", "OIL.NS"],
    },
    "paints_coatings": {
        "sector": "Basic Materials",
        "industry": "Specialty Chemicals",
        "keywords": ("paint", "coating", "specialty chemical", "adhesive"),
        "peers": ["ASIANPAINT.NS", "BERGEPAINT.NS", "KANSAINER.NS", "PIDILITIND.NS", "INDIGOPNTS.NS", "AKZOINDIA.NS", "GRASIM.NS"],
    },
    "industrial_metals_mining": {
        "sector": "Basic Materials",
        "industry": "Other Industrial Metals & Mining",
        "keywords": ("metal", "mining", "mineral", "micron", "steel", "aluminum", "aluminium", "zinc", "coal"),
        "peers": ["20MICRONS.NS", "MOIL.NS", "GMDC.NS", "ASHAPURMIN.NS", "NMDC.NS", "VEDL.NS", "HINDZINC.NS", "TATASTEEL.NS", "HINDALCO.NS"],
    },
    "fmcg": {
        "sector": "Consumer Defensive",
        "industry": "Household & Personal Products",
        "keywords": ("packaged food", "household", "personal products", "tobacco", "fmcg", "consumer defensive"),
        "peers": ["HINDUNILVR.NS", "ITC.NS", "NESTLEIND.NS", "BRITANNIA.NS", "TATACONSUM.NS", "DABUR.NS", "MARICO.NS", "GODREJCP.NS"],
    },
    "auto": {
        "sector": "Consumer Cyclical",
        "industry": "Auto Manufacturers",
        "keywords": ("auto manufacturer", "automobiles", "motor"),
        "peers": ["MARUTI.NS", "M&M.NS", "TATAMOTORS.NS", "TMPV.NS", "BAJAJ-AUTO.NS", "EICHERMOT.NS", "TVSMOTOR.NS"],
    },
    "pharma": {
        "sector": "Healthcare",
        "industry": "Drug Manufacturers - Specialty & Generic",
        "keywords": ("drug manufacturer", "pharma", "pharmaceutical", "biotech"),
        "peers": ["SUNPHARMA.NS", "DRREDDY.NS", "CIPLA.NS", "DIVISLAB.NS", "LUPIN.NS", "AUROPHARMA.NS", "TORNTPHARM.NS"],
    },
}

_SYMBOL_TO_SUBGROUP: Dict[str, str] = {}
for _grp, _cfg in PEER_SUB_GROUPS.items():
    for _peer_sym in _cfg["peers"]:  # type: ignore[index]
        _root = str(_peer_sym).upper().split(".")[0]
        _SYMBOL_TO_SUBGROUP[_root] = _grp


def strip_exchange_suffix(symbol: Optional[str]) -> str:
    """Normalizes a ticker to its uppercase root without .NS/.BO suffix."""
    s = (symbol or "").strip().upper()
    if s.endswith(".NS") or s.endswith(".BO"):
        return s[:-3]
    return s


def is_generic_label(val: Optional[str]) -> bool:
    """Returns True when a sector/industry label is missing or a generic placeholder."""
    return (val or "").strip().lower() in _GENERIC_LABELS


def resolve_sector_and_industry(
    symbol: Optional[str],
    company_name: Optional[str] = None,
    sector: Optional[str] = None,
    industry: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolves non-generic Sector & Industry via Yahoo metadata -> canonical map -> keyword heuristics."""
    root = strip_exchange_suffix(symbol)
    canonical = CANONICAL_COMPANIES.get(root)

    sec_out = (sector or "").strip()
    ind_out = (industry or "").strip()

    if is_generic_label(sec_out):
        sec_out = ""
    if is_generic_label(ind_out):
        ind_out = ""

    if canonical:
        if not sec_out:
            sec_out = canonical[0]
        if not ind_out:
            ind_out = canonical[1]

    if not sec_out or not ind_out:
        blob = f"{root} {(company_name or '')} {ind_out} {sec_out}".lower()
        for grp_cfg in PEER_SUB_GROUPS.values():
            keywords = grp_cfg["keywords"]  # type: ignore[index]
            if any(kw in blob for kw in keywords):
                if not sec_out:
                    sec_out = str(grp_cfg["sector"])
                if not ind_out:
                    ind_out = str(grp_cfg["industry"])
                break

    return (sec_out or "General", ind_out or "General")


def resolve_company_display_name(symbol: Optional[str], current_name: Optional[str] = None) -> str:
    """Replaces blank or ticker-echo names like 'HDFCBANK.NS' with canonical company names when known."""
    clean_sym = (symbol or "").strip().upper()
    root = strip_exchange_suffix(clean_sym)
    cur = (current_name or "").strip()
    if cur and cur.upper() not in (clean_sym, root):
        return cur
    canonical = CANONICAL_COMPANIES.get(root)
    if canonical:
        return canonical[2]
    return cur or clean_sym or root


def resolve_peer_subgroup(
    symbol: Optional[str],
    sector: Optional[str] = None,
    industry: Optional[str] = None,
    company_name: Optional[str] = None,
) -> Optional[str]:
    """Returns canonical PEER_SUB_GROUPS key for a stock, or None if unmatched."""
    root = strip_exchange_suffix(symbol)
    if root in _SYMBOL_TO_SUBGROUP:
        return _SYMBOL_TO_SUBGROUP[root]

    ind_l = (industry or "").lower()
    sec_l = (sector or "").lower()
    name_l = (company_name or "").lower()
    blob = f"{root.lower()} {ind_l} {name_l}"

    # Match strict industry/keyword hints first (avoid matching broad word 'tech' against oilfield services unless sector matches)
    for grp_key, cfg in PEER_SUB_GROUPS.items():
        keywords = cfg["keywords"]  # type: ignore[index]
        if any(kw in ind_l for kw in keywords):
            return grp_key
    for grp_key, cfg in PEER_SUB_GROUPS.items():
        if grp_key == "it_services" and sec_l and "technology" not in sec_l and "it" not in blob:
            continue
        keywords = cfg["keywords"]  # type: ignore[index]
        if any(kw in blob for kw in keywords):
            return grp_key
    return None


def classify_peer_inclusion(
    target_symbol: Optional[str],
    peer_symbol: Optional[str],
    peer_debt: Optional[float] = None,
    peer_mcap: Optional[float] = None,
    target_debt: Optional[float] = None,
    target_mcap: Optional[float] = None,
) -> tuple[int, str]:
    """
    Classifies whether a sector peer should be included (1) or excluded (0) in default
    WACC/Comps medians & quartiles, with an explicit transparent rationale.
    """
    t_root = strip_exchange_suffix(target_symbol)
    p_root = strip_exchange_suffix(peer_symbol)

    paint_core = {"ASIANPAINT", "BERGEPAINT", "KANSAINER", "INDIGOPNTS", "AKZOINDIA"}
    conglomerate_roots = {"GRASIM", "RELIANCE", "ADANIENT", "ITC", "LT"}

    if t_root in paint_core:
        if p_root == "GRASIM":
            return 0, "Excluded default: diversified conglomerate w/ financial services & cement"
        if p_root == "PIDILITIND":
            return 0, "Excluded default: adjacent adhesives / construction chemicals monopoly"
        if p_root in paint_core:
            return 1, "Core pure-play paints peer"

    if p_root in conglomerate_roots and t_root not in conglomerate_roots:
        return 0, "Excluded default: diversified conglomerate skews leverage/multiples"

    if (
        peer_debt is not None and peer_mcap and peer_mcap > 0
        and target_mcap and target_mcap > 0
    ):
        p_de = peer_debt / peer_mcap
        t_de = (target_debt or 0.0) / target_mcap
        if p_de > 0.75 and t_de < 0.25:
            return 0, "Excluded default: outlier conglomerate leverage (D/MCap > 75%)"

    return 1, "Core sector peer"


def get_flagship_peers_for(
    symbol: Optional[str],
    sector: Optional[str] = None,
    industry: Optional[str] = None,
    company_name: Optional[str] = None,
    currency: str = "INR",
) -> List[str]:
    """Returns curated flagship peers excluding the target ticker."""
    clean_sym = (symbol or "").strip().upper()
    if (currency or "").strip().upper() == "USD":
        return [s for s in ["AAPL", "MSFT", "GOOGL", "NVDA", "AMZN", "META"] if s != clean_sym]

    grp = resolve_peer_subgroup(clean_sym, sector, industry, company_name)
    if grp and grp in PEER_SUB_GROUPS:
        peers = list(PEER_SUB_GROUPS[grp]["peers"])  # type: ignore[arg-type]
        return [p for p in peers if p != clean_sym]
    return []
