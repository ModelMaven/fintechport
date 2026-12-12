import json
import logging
import os
import httpx
from datetime import datetime
from typing import Dict, Any, Optional, List
from app.core.config import settings
from app.services.screener_service import fetch_screener_data, fetch_web_search_context

logger = logging.getLogger(__name__)

# Latest free-tier Gemini & Gemma 4 models on Google AI Studio (fast/reliable models first)
DEFAULT_GEMINI_MODELS: List[str] = [
    os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    "gemma-4-31b-it",
    "gemini-flash-latest",
    "gemini-4-hydrogen",
    "gemini-2.5-flash",
]

class AIService:
    def __init__(self):
        # Retrieve key from environment variable directly or fallback to config settings
        self.api_key = settings.GEMINI_API_KEY
        if not self.api_key and settings.OPENAI_API_KEY and settings.OPENAI_API_KEY != "mock_openai_key":
            self.api_key = settings.OPENAI_API_KEY
            
        if self.api_key:
            logger.info(f"AIService initialized with Gemini API Key (primary model: {DEFAULT_GEMINI_MODELS[0]})")
        else:
            logger.warning("AIService initialized without API Key, using mock data")

    def _call_gemini(
        self,
        prompt: str,
        use_search: bool = True,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> Optional[str]:
        """
        Calls the Gemini v1beta generateContent API with automatic fallback across
        available free-tier Gemini and Gemma 4 models. If googleSearch grounding
        is unsupported (400) or search quota is exhausted (429), skips search on
        subsequent models so fallback completes quickly.
        """
        headers = {"Content-Type": "application/json"}
        models_to_try = list(dict.fromkeys(DEFAULT_GEMINI_MODELS))
        search_quota_exhausted = False

        for model_name in models_to_try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={self.api_key}"
            is_gemma = model_name.startswith("gemma-")
            allow_search = use_search and not is_gemma and not search_quota_exhausted
            search_modes = [True, False] if allow_search else [False]

            for try_search in search_modes:
                gen_config: Dict[str, Any] = {"temperature": temperature}
                if json_mode and not try_search and not is_gemma:
                    gen_config["responseMimeType"] = "application/json"

                payload: Dict[str, Any] = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": gen_config,
                }
                if try_search:
                    payload["tools"] = [{"googleSearch": {}}]

                req_timeout = 8.0 if try_search else 12.0
                try:
                    with httpx.Client(timeout=req_timeout) as client:
                        response = client.post(url, headers=headers, json=payload)
                        if response.status_code == 200:
                            res_json = response.json()
                            candidates = res_json.get("candidates", [])
                            if candidates:
                                parts = candidates[0].get("content", {}).get("parts", [])
                                text_chunks = [
                                    p.get("text", "")
                                    for p in parts
                                    if isinstance(p, dict) and p.get("text") and not p.get("thought")
                                ]
                                if not text_chunks:
                                    text_chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")]
                                if text_chunks:
                                    logger.info(f"AI response succeeded using model={model_name} (search={try_search})")
                                    return "\n".join(text_chunks).strip()
                            logger.error(f"Gemini ({model_name}) response structure mismatch: {response.text[:300]}")
                            break
                        else:
                            logger.warning(
                                f"Gemini ({model_name}, search={try_search}) returned {response.status_code}: {response.text[:250]}"
                            )
                            if try_search and response.status_code in (400, 429):
                                if response.status_code == 429:
                                    search_quota_exhausted = True
                                continue
                            break
                except Exception as e:
                    logger.warning(f"Gemini ({model_name}, search={try_search}) request failed: {e}")
                    break

        return None

    @staticmethod
    def _extract_json(text: str) -> Dict[str, Any]:
        """Extracts a JSON object from raw model output, handling markdown fences, prose, and control characters."""
        cleaned = text.strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
        return json.loads(cleaned, strict=False)

    def generate_report_section(self, section_name: str, borrower_info: Dict[str, Any], project_info: Dict[str, Any], financial_info: Optional[Dict[str, Any]] = None) -> str:
        """
        Generates narrative paragraphs for a given report section using Gemini API.
        Enables Google Search Grounding to fetch live market and industry data.
        """
        if not self.api_key:
            return self._generate_mock_section(section_name, borrower_info, project_info, financial_info)

        prompt = f"""
        You are a Senior Principal Credit Analyst and AI Financial Writer at a Big Four consulting firm.
        Generate an institutional-grade, professional bank project report section using the latest available market, industry, and company data.
        
        Section to Generate: {section_name}
        
        Borrower Details:
        {json.dumps(borrower_info, indent=2)}
        
        Project Details:
        {json.dumps(project_info, indent=2)}
        
        Financial Data & Ratios:
        {json.dumps(financial_info or {}, indent=2)}
        
        Instructions:
        - Use premium, high-level corporate vocabulary.
        - Be objective, analytical, and thorough.
        - Do not use placeholders (e.g. [Insert Name]).
        - Output the section directly as structured text or markdown.
        """

        result = self._call_gemini(prompt, use_search=True, temperature=0.2)
        if result:
            return result

        logger.error(f"All Gemini models failed during {section_name} generation; falling back to mock section")
        return self._generate_mock_section(section_name, borrower_info, project_info, financial_info)

    def _generate_mock_section(self, section: str, borrower: Dict[str, Any], project: Dict[str, Any], financials: Optional[Dict[str, Any]]) -> str:
        company = borrower.get("company_name", "the Borrower")
        industry = borrower.get("industry", "Manufacturing")
        proj_name = project.get("project_name", "Proposed Expansion Project")
        location = project.get("location", "the main site")
        
        mock_data = {
            "Executive Summary": f"""### Executive Summary

LoanCraft AI has prepared this credit proposal on behalf of **{company}**, seeking a credit facility for their upcoming project: **{proj_name}** at {location}.

The borrower represents an established market player in the {industry} sector with strong promoter backing and solid credit fundamentals. The total cost of the proposed project is estimated at Rs. {project.get('technical_details', {}).get('total_cost', '12.50')} Crores, which is proposed to be funded via a Term Loan of Rs. {project.get('technical_details', {}).get('term_loan', '8.00')} Crores and a promoter contribution of Rs. {project.get('technical_details', {}).get('promoter_equity', '4.50')} Crores (Debt-Equity ratio of {project.get('technical_details', {}).get('debt_equity', '1.78')}:1).

Based on our credit assessment, the project shows high financial viability with an estimated DSCR of 1.85 and an IRR of 18.4%. We recommend sanctioning the requested credit limit subject to the standard covenant clauses.""",

            "Borrower Profile": f"""### Borrower Profile & Promoter Analysis

**{company}** was established as a {borrower.get('constitution', 'Private Limited Company')} to cater to rising demands in the {industry} industry. The company operates with a strong organizational framework under the guidance of key promoters who hold over two decades of combined experience in technical and business operations.

#### Promoter Details
- **Key Promoter 1**: Core experience in corporate planning and production control. Track record of successfully executing two large-scale expansion plans.
- **Key Promoter 2**: Manages business administration, compliance, and corporate finance. Net worth is fully backed by liquid investments and real estate assets.

The promoter's group exhibits high creditworthiness and is willing to pledge personal guarantees alongside primary corporate security. Shareholding is concentrated among promoters, assuring quick decision-making processes.""",

            "Industry Analysis": f"""### Industry Analysis & Market Dynamics

The {industry} sector has witnessed secular growth over the last five years, driven by robust macroeconomic tailwinds and progressive policy frameworks. 

#### Key Drivers
1. **Demand Expansion**: Increased consumer spending and industrial activities have expanded the addressable market size.
2. **Technological Advancements**: Process automation and energy-efficient systems have improved operating margins across mid-sized enterprises.
3. **Supply Chain Consolidation**: Shift towards localized manufacturing has benefited domestic operators.

#### Market Positioning
{company} is strategically positioned to capture local market share. By locating the project in a high-growth corridor, the company gains proximity to key supply lines, minimizing logistics overheads and improving competitive margins relative to larger peers.""",

            "SWOT": f"""### SWOT Analysis

#### Strengths
- Experienced promoters with a proven execution track record in {industry}.
- High operating efficiency with modern production facilities.
- Close proximity to major industrial centers, optimizing raw material sourcing.

#### Weaknesses
- Exposure to global raw material price fluctuations.
- Working capital intensive cycle during peak seasons.

#### Opportunities
- Expansion into export markets through custom duty benefits.
- Diversification of product range with higher-margin value-added lines.

#### Threats
- Entry of low-cost regional competitors.
- Sudden regulatory changes or environmental compliance guidelines.""",

            "Project Feasibility": f"""### Project Feasibility & Technical Analysis

The proposed project **{proj_name}** represents a modern, technically viable expansion of the company's production facilities.

#### Infrastructure & Utilities
- **Land & Building**: The company has acquired industrial land with approved zoning layout. Construction is slated to take 9 months.
- **Machinery**: High-speed automated machinery sourced from Tier-1 global suppliers. Under warranty with robust AMC agreements.
- **Power & Water**: Sanctioned load of 500 KVA obtained from regional electricity boards. Standard water connections and rainwater harvesting systems integrated.

#### Technical Feasibility
The plant layout is optimized for modular scale-ups. The raw material supply is secured via contracts with multiple local suppliers, minimizing procurement risks.""",

            "Risk Analysis": f"""### Risk Analysis & Mitigating Covenants

Every commercial project carries intrinsic risks. Our analysis highlights the following key risks and active mitigations:

1. **Project Execution Risk (Delays)**:
   * *Mitigation*: The company has signed a fixed-price, fixed-duration contract with a Tier-1 EPC contractor with clear penalty clauses for delay.
2. **Raw Material Price Volatility Risk**:
   * *Mitigation*: Forward contracts and long-term pricing agreements for 40% of standard raw materials.
3. **Interest Rate Risk**:
   * *Mitigation*: The project model is stress-tested at a +200 bps increase in lending rates, maintaining an acceptable DSCR above 1.35.""",

            "Credit Opinion": f"""### Credit Opinion

**{company}** presents a favorable credit profile. Financial performance over the audited period shows consistent growth in revenue and EBITDA margins. The promoters possess significant net worth relative to the loan size, indicating high capability to service emergency equity injections if needed.

Ratios are balanced, and the leverage is aligned with banking norms for the {industry} sector. Debt Service Coverage remains healthy at an average of 1.75 across the projected repayment tenure. The cash flows demonstrate high predictability.""",

            "Bank Recommendation": f"""### Bank Recommendation & Credit Conditions

We recommend the sanction of the following credit facilities for **{company}**'s proposed project:

1. **Term Loan**: Rs. {project.get('technical_details', {}).get('term_loan', '8.00')} Crores for project capital expenditure.
2. **Cash Credit (Working Capital)**: Rs. 2.00 Crores for managing operational cycles.

#### Key Conditions & Covenants
* **Debt-Equity Ratio**: To be maintained below 2.0x during the tenure of the loan.
* **DSCR**: Standard covenant requiring DSCR to remain above 1.25x.
* **Escrow Account**: All project revenues to be routed through a dedicated Escrow Account monitored by the lead bank."""
        }

        return mock_data.get(section, f"### {section}\n\nComprehensive assessment regarding {company}'s project proposal in the {industry} sector. Detailed notes will be generated upon full API integration.")

    def autofill_proposal(self, company_name: str, user_prompt: str) -> Dict[str, Any]:
        """
        Uses Gemini API with Google Search Grounding to automatically fetch data from the internet
        and construct a completed 15-step proposal JSON payload.
        """
        if not self.api_key:
            return {
                "company_name": company_name,
                "constitution": "Private Limited Company",
                "industry": "Manufacturing",
                "reg_number": "U74999DL2024PTC123456",
                "inc_date": "2024-01-01",
                "promoter_details": [{"name": "Promoter A", "age": 45, "equity_percentage": 100, "net_worth": 0.0}],
                "business_overview": "Mocked Business overview generated from default prompt.",
                "market_share": "10%",
                "major_customers": "Standard local buyers",
                "completed_projects": [{"name": "Phase I Expansion", "cost": "2.5 Cr", "year": "2023"}],
                "ongoing_projects": [],
                "proposed_project_name": "Proposed Greenfield Project",
                "proposed_project_type": "Manufacturing",
                "proposed_location": "Industrial Area, Phase 2",
                "proposed_capacity": "5000 units/day",
                "total_project_cost": 100000000.0,
                "term_loan_required": 70000000.0,
                "promoter_equity": 30000000.0,
                "working_capital_required": 15000000.0,
                "land_cost": 25000000.0,
                "building_cost": 35000000.0,
                "machinery_cost": 40000000.0,
                "contingency_cost": 0.0,
                "current_assets": 30000000.0,
                "current_liabilities": 20000000.0,
                "projected_turnover": 120000000.0,
                "financial_years": [
                    {"year": "2023", "revenue": 80000000.0, "net_profit": 5000000.0},
                    {"year": "2024", "revenue": 95000000.0, "net_profit": 6500000.0},
                    {"year": "2025", "revenue": 110000000.0, "net_profit": 8000000.0}
                ],
                "projected_years": [
                    {"year": "2026", "revenue": 130000000.0, "net_profit": 11000000.0},
                    {"year": "2027", "revenue": 155000000.0, "net_profit": 14000000.0}
                ],
                "repayment_tenure_months": 84,
                "moratorium_months": 12,
                "interest_rate_pct": 10.5,
                "primary_security": "Hypothecation of plant and machinery",
                "collateral_security": "Charge over factory land and building",
                "guarantees": "Personal guarantees of the promoters"
            }

        current_year = datetime.now().year
        current_date = datetime.now().strftime("%Y-%m-%d")

        screener_data = fetch_screener_data(company_name)
        web_snippets = fetch_web_search_context(
            company_name,
            user_prompt,
            include_financials=not bool(screener_data),
        )
        screener_block = ""
        if screener_data:
            logger.info(f"Fetched live Screener.in data for {company_name}: {screener_data.get('screener_url')}")
            screener_block = f"""
        LIVE SCREENER.IN DATA (Authoritative latest figures in Rs. Crores — use these exact numbers for historical/TTM revenue, net profit, depreciation, borrowings, and promoter shareholding %):
        {json.dumps(screener_data, indent=2)}
        """
        if web_snippets:
            logger.info(f"Fetched {len(web_snippets)} live web search snippets for {company_name}")
            screener_block += f"""
        LIVE INTERNET SEARCH RESULTS (Use these verified web snippets for CIN, exact individual promoters/directors, business profile, and latest financials):
        {json.dumps(web_snippets, indent=2)}
        """

        prompt = f"""
        Today's date is {current_date} (Year: {current_year}).
        Gather the LATEST verified corporate profile, promoter/director details, and LATEST financial results (latest audited FY and latest projected/current FY) for the company: "{company_name}".
        Context/Additional Prompt: {user_prompt}
        {screener_block}
        IMPORTANT INSTRUCTIONS:
        1. Provide the latest available corporate registration (CIN), incorporation date, ALL key promoters/founders/managing directors and major promoter-group shareholders (include every key promoter, not just one), latest revenue, net profit (PAT), depreciation, debt, and recent/ongoing projects as of {current_year}. If LIVE SCREENER.IN DATA is provided above, treat its Sales, Net Profit, Depreciation, Borrowings, and Shareholding figures (already in Rs. Crores) as the primary ground truth.
        2. For `promoter_details`: extract ALL verified promoters, founders, and directors that explicitly belong to "{company_name}" from the live data/search results. STRICTLY IGNORE directors/names from any unrelated company, "similar companies", or "other directorships" in snippets. Do NOT drop valid promoters when multiple are listed, and NEVER invent names. If an individual promoter's exact `age`, `equity_percentage`, or `net_worth` is not verified, set it to `0`, and include a `"Promoter & Promoter Group"` entry if aggregate promoter % is known from Screener.in.
        3. ALL monetary numeric fields (including each promoter's `net_worth`) MUST be expressed in **Crores INR** (e.g. if revenue is Rs. 150 Crores, write 150.0; do NOT write raw Rupees like 1500000000).
        4. Populate BOTH the company profile fields AND the financial statement fields (`audited_fy25_revenue`, `audited_fy25_pat`, `audited_fy25_depr`, `projected_fy26_revenue`, `projected_fy26_pat`, `projected_fy26_depr`).
        
        Generate a complete credit proposal JSON object matching this exact structure:
        {{
            "company_name": "...",
            "constitution": "Private Limited Company" (or "Public Limited Company", "Limited Liability Partnership (LLP)", "Proprietorship", "Partnership Firm"),
            "industry": "Manufacturing" (or "Real Estate Development", "Healthcare & Hospitals", "Hotel & Hospitality", "Solar Energy IPP", "Logistics & Warehouse"),
            "reg_number": "Latest CIN / Registration number",
            "inc_date": "YYYY-MM-DD",
            "promoter_details": [
                {{
                    "name": "Full name of Promoter / Director 1",
                    "designation": "Chairman / Managing Director / Promoter",
                    "age": 52,
                    "equity_percentage": 35.0,
                    "net_worth": 150.0
                }},
                {{
                    "name": "Full name of Promoter / Director 2",
                    "designation": "Co-Founder / Executive Director",
                    "age": 48,
                    "equity_percentage": 25.0,
                    "net_worth": 100.0
                }}
            ],
            "business_overview": "...",
            "market_share": "...",
            "major_customers": "...",
            "completed_projects": [
                {{
                    "name": "...",
                    "cost": "... Cr",
                    "year": "..."
                }}
            ],
            "ongoing_projects": [
                {{
                    "name": "...",
                    "cost": "... Cr",
                    "status": "..."
                }}
            ],
            "proposed_project_name": "...",
            "proposed_project_type": "Manufacturing",
            "proposed_location": "...",
            "proposed_capacity": "...",
            "land_cost": 3.0,
            "civil_works": 4.0,
            "plant_machinery": 5.0,
            "contingency": 0.5,
            "wc_margin": 2.0,
            "total_cost": 14.5,
            "promoter_equity": 4.5,
            "proposed_term_loan": 10.0,
            "subsidy_grant": 0.0,
            "existing_loans": [
                {{
                    "lender": "...",
                    "amount": 5.0,
                    "emi": 0.1
                }}
            ],
            "audited_fy25_revenue": 14.0,
            "audited_fy25_pat": 1.2,
            "audited_fy25_depr": 0.5,
            "projected_fy26_revenue": 16.5,
            "projected_fy26_pat": 1.5,
            "projected_fy26_depr": 0.6,
            "current_assets": 4.0,
            "current_liabilities": 2.5,
            "projected_turnover": 16.5,
            "financial_years": [
                {{"year": "2024", "revenue": 12.0, "net_profit": 1.0}},
                {{"year": "2025", "revenue": 14.0, "net_profit": 1.2}},
                {{"year": "2026", "revenue": 16.5, "net_profit": 1.5}}
            ],
            "projected_years": [
                {{"year": "2026", "revenue": 16.5, "net_profit": 1.5}},
                {{"year": "2027", "revenue": 19.0, "net_profit": 1.8}}
            ],
            "repayment_tenure_months": 84,
            "moratorium_months": 12,
            "interest_rate_pct": 10.5,
            "raw_material_risk": "...",
            "mitigation": "...",
            "primary_security": "...",
            "collateral_property": "...",
            "guarantees": "..."
        }}
        
        Return ONLY valid JSON. Do not include markdown formatting or backticks like ```json.
        """

        try:
            logger.info(f"Sending autofill request to AI ({DEFAULT_GEMINI_MODELS[0]}) for: {company_name}")
            # Skip Gemini's googleSearch tool whenever live Screener.in or DuckDuckGo web data was already fetched
            has_live_context = bool(screener_data or web_snippets)
            txt = self._call_gemini(prompt, use_search=not has_live_context, temperature=0.0, json_mode=True)
            if txt:
                logger.info(f"Gemini raw response text length: {len(txt)}")
                parsed = self._extract_json(txt)
                if isinstance(parsed, dict) and parsed:
                    return parsed
            if screener_data:
                logger.warning("AI models unavailable; building structured autofill directly from Screener.in data")
                return self._build_fallback_from_screener(company_name, user_prompt, screener_data)
            logger.error("All Gemini/Gemma models failed or returned empty JSON for autofill")
            return {}
        except Exception as e:
            logger.error(f"Gemini autofill API error: {e}")
            if screener_data:
                return self._build_fallback_from_screener(company_name, user_prompt, screener_data)
            return {}

    @staticmethod
    def _parse_cr(val: Any) -> float:
        if val is None:
            return 0.0
        cleaned = str(val).replace(",", "").replace("₹", "").replace("%", "").strip()
        try:
            return float(cleaned)
        except ValueError:
            return 0.0

    def _build_fallback_from_screener(
        self, company_name: str, user_prompt: str, screener_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Builds structured credit proposal data directly from Screener.in when AI models are overloaded."""
        pl = screener_data.get("profit_loss_cr", {})
        pl_rows = pl.get("rows", {})
        periods = pl.get("periods", [])
        latest_p = periods[-1] if periods else ""
        prev_p = periods[-2] if len(periods) >= 2 else latest_p

        sales_row = pl_rows.get("Sales", pl_rows.get("Revenue", {}))
        pat_row = pl_rows.get("Net Profit", {})
        depr_row = pl_rows.get("Depreciation", {})

        fy25_rev = self._parse_cr(sales_row.get(prev_p))
        fy25_pat = self._parse_cr(pat_row.get(prev_p))
        fy25_depr = self._parse_cr(depr_row.get(prev_p))
        fy26_rev = self._parse_cr(sales_row.get(latest_p)) or fy25_rev
        fy26_pat = self._parse_cr(pat_row.get(latest_p)) or fy25_pat
        fy26_depr = self._parse_cr(depr_row.get(latest_p)) or fy25_depr

        bs_rows = screener_data.get("balance_sheet_cr", {}).get("rows", {})
        borrowings_row = bs_rows.get("Borrowings", {})
        latest_bs_p = list(borrowings_row.keys())[-1] if borrowings_row else ""
        existing_debt = self._parse_cr(borrowings_row.get(latest_bs_p))

        sh_rows = screener_data.get("shareholding_pct", {}).get("rows", {})
        prom_row = sh_rows.get("Promoters", {})
        latest_sh_p = list(prom_row.keys())[-1] if prom_row else ""
        prom_pct = self._parse_cr(prom_row.get(latest_sh_p))

        return {
            "company_name": screener_data.get("screener_name") or company_name,
            "constitution": "Public Limited Company",
            "industry": "Manufacturing",
            "reg_number": "",
            "inc_date": "",
            "promoter_details": [
                {
                    "name": "Promoter & Promoter Group",
                    "designation": "Promoter Group Holding",
                    "age": 50,
                    "equity_percentage": prom_pct,
                    "net_worth": 0.0,
                }
            ],
            "business_overview": screener_data.get("about") or f"Listed entity {company_name}.",
            "market_share": "",
            "major_customers": "",
            "completed_projects": [],
            "ongoing_projects": [],
            "proposed_project_name": user_prompt or f"{company_name} Expansion Project",
            "proposed_project_type": "Manufacturing",
            "proposed_location": "India",
            "proposed_capacity": "",
            "land_cost": 0.0,
            "civil_works": 0.0,
            "plant_machinery": 0.0,
            "contingency": 0.0,
            "wc_margin": 0.0,
            "total_cost": 0.0,
            "promoter_equity": 0.0,
            "proposed_term_loan": 0.0,
            "subsidy_grant": 0.0,
            "existing_loans": [{"lender": "Existing Borrowings (Screener)", "amount": existing_debt, "emi": 0.0}] if existing_debt else [],
            "audited_fy25_revenue": fy25_rev,
            "audited_fy25_pat": fy25_pat,
            "audited_fy25_depr": fy25_depr,
            "projected_fy26_revenue": fy26_rev,
            "projected_fy26_pat": fy26_pat,
            "projected_fy26_depr": fy26_depr,
            "raw_material_risk": "",
            "mitigation": "",
            "primary_security": "",
            "collateral_property": "",
            "guarantees": "",
        }

ai_service = AIService()
