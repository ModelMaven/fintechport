import json
import logging
import os
import httpx
from typing import Dict, Any, Optional, List
from app.core.config import settings

logger = logging.getLogger(__name__)

# Latest free-tier Gemini models on Google AI Studio (in priority order, keeping 2.5-flash as proven fallback)
DEFAULT_GEMINI_MODELS: List[str] = [
    os.getenv("GEMINI_MODEL", "gemini-4-hydrogen"),
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
]

class AIService:
    def __init__(self):
        # Retrieve key from environment variable directly or fallback to config settings
        self.api_key = settings.GEMINI_API_KEY
        if not self.api_key and settings.OPENAI_API_KEY and settings.OPENAI_API_KEY != "mock_openai_key":
            self.api_key = settings.OPENAI_API_KEY
        self._discovered_models: Optional[List[str]] = None
            
        if self.api_key:
            logger.info(f"AIService initialized with Gemini API Key (primary model: {DEFAULT_GEMINI_MODELS[0]})")
        else:
            logger.warning("AIService initialized without API Key, using mock data")

    def _get_candidate_models(self) -> List[str]:
        """
        Returns prioritized Gemini model IDs, enriched with live models discovered
        from Google AI Studio's /v1beta/models endpoint for this API key.
        """
        candidates = list(dict.fromkeys(DEFAULT_GEMINI_MODELS))
        if self._discovered_models is None and self.api_key:
            try:
                list_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={self.api_key}"
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(list_url)
                    if resp.status_code == 200:
                        models_data = resp.json().get("models", [])
                        valid = []
                        for m in models_data:
                            methods = m.get("supportedGenerationMethods", [])
                            name = m.get("name", "")
                            if "generateContent" in methods and name.startswith("models/"):
                                model_id = name.replace("models/", "", 1)
                                if "gemini" in model_id and "tts" not in model_id and "image" not in model_id and "embedding" not in model_id:
                                    valid.append(model_id)
                        self._discovered_models = valid
                        logger.info(f"Discovered Gemini models for API key: {valid[:10]}")
                    else:
                        self._discovered_models = []
            except Exception as e:
                logger.warning(f"Failed to list Gemini models: {e}")
                self._discovered_models = []

        if self._discovered_models:
            # Prefer our priority list filtered to what actually exists, then any remaining discovered flash/hydrogen models
            existing_set = set(self._discovered_models)
            prioritized = [m for m in candidates if m in existing_set]
            # Add newest discovered flash/hydrogen/pro models not in our static list
            extras = [
                m for m in reversed(self._discovered_models)
                if m not in prioritized and any(k in m for k in ("hydrogen", "flash", "gemini-4", "gemini-3", "gemini-2.5"))
            ]
            combined = prioritized + extras
            if combined:
                return combined[:5]

        return candidates

    def _call_gemini(self, prompt: str, use_search: bool = True, temperature: float = 0.2) -> Optional[str]:
        """
        Calls the Gemini v1beta generateContent API with automatic fallback across
        available free-tier models (and without googleSearch if a model rejects the tool).
        """
        headers = {"Content-Type": "application/json"}
        models_to_try = self._get_candidate_models()

        for model_name in models_to_try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={self.api_key}"
            search_modes = [True, False] if use_search else [False]

            for try_search in search_modes:
                payload: Dict[str, Any] = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": temperature},
                }
                if try_search:
                    payload["tools"] = [{"googleSearch": {}}]

                try:
                    with httpx.Client(timeout=25.0) as client:
                        response = client.post(url, headers=headers, json=payload)
                        if response.status_code == 200:
                            res_json = response.json()
                            candidates = res_json.get("candidates", [])
                            if candidates:
                                parts = candidates[0].get("content", {}).get("parts", [])
                                text_chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")]
                                if text_chunks:
                                    return "\n".join(text_chunks).strip()
                            logger.error(f"Gemini ({model_name}) response structure mismatch: {response.text}")
                            break
                        else:
                            logger.warning(
                                f"Gemini ({model_name}, search={try_search}) returned {response.status_code}: {response.text[:300]}"
                            )
                            # Only retry same model without search if 400 (tool unsupported); for 404/429/5xx move to next model
                            if response.status_code != 400:
                                break
                except Exception as e:
                    logger.warning(f"Gemini ({model_name}, search={try_search}) request failed: {e}")
                    break

        return None

    @staticmethod
    def _extract_json(text: str) -> Dict[str, Any]:
        """Extracts a JSON object from raw model output, handling markdown fences or surrounding prose."""
        cleaned = text.strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
        return json.loads(cleaned)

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
        Uses Gemini API with Google Search Grounding to automatically fetch latest company
        profile & financial data from the internet and construct a completed 15-step proposal JSON payload.
        """
        if not self.api_key:
            return {
                "company_name": company_name,
                "constitution": "Private Limited Company",
                "industry": "Manufacturing",
                "reg_number": "U74999DL2024PTC123456",
                "inc_date": "2024-01-01",
                "promoter_details": [{"name": "Promoter A", "age": 45, "equity_percentage": 100, "net_worth": 5.0}],
                "business_overview": "Mocked Business overview generated from default prompt.",
                "market_share": "10%",
                "major_customers": "Standard local buyers",
                "completed_projects": [{"name": "Phase I Expansion", "cost": "2.5 Cr", "year": "2023"}],
                "ongoing_projects": [],
                "proposed_project_name": "Proposed Greenfield Project",
                "proposed_project_type": "Manufacturing",
                "proposed_location": "Industrial Area, Phase 2",
                "proposed_capacity": "5000 units/day",
                "total_cost": 10.0,
                "total_project_cost": 10.0,
                "proposed_term_loan": 7.0,
                "term_loan_required": 7.0,
                "promoter_equity": 3.0,
                "subsidy_grant": 0.0,
                "wc_margin": 1.5,
                "working_capital_required": 1.5,
                "land_cost": 2.5,
                "civil_works": 3.5,
                "building_cost": 3.5,
                "plant_machinery": 4.0,
                "machinery_cost": 4.0,
                "contingency": 0.0,
                "contingency_cost": 0.0,
                "existing_loans": [],
                "audited_fy25_revenue": 11.0,
                "audited_fy25_pat": 0.8,
                "audited_fy25_depr": 0.4,
                "projected_fy26_revenue": 13.0,
                "projected_fy26_pat": 1.1,
                "projected_fy26_depr": 0.5,
                "current_assets": 3.0,
                "current_liabilities": 2.0,
                "projected_turnover": 12.0,
                "financial_years": [
                    {"year": "2023", "revenue": 8.0, "net_profit": 0.5},
                    {"year": "2024", "revenue": 9.5, "net_profit": 0.65},
                    {"year": "2025", "revenue": 11.0, "net_profit": 0.8}
                ],
                "projected_years": [
                    {"year": "2026", "revenue": 13.0, "net_profit": 1.1},
                    {"year": "2027", "revenue": 15.5, "net_profit": 1.4}
                ],
                "repayment_tenure_months": 84,
                "moratorium_months": 12,
                "interest_rate_pct": 10.5,
                "raw_material_risk": "Volatility in key industrial raw material prices",
                "mitigation": "Long-term supplier contracts and quarterly price pass-through clauses",
                "primary_security": "Hypothecation of plant and machinery",
                "collateral_property": "Charge over factory land and building",
                "collateral_security": "Charge over factory land and building",
                "guarantees": "Personal guarantees of the promoters"
            }

        from datetime import datetime
        current_year = datetime.now().year
        current_date = datetime.now().strftime("%Y-%m-%d")

        prompt = f"""
        Today's date is {current_date} (Year: {current_year}).
        Use Google Search to fetch the LATEST verified corporate profile, promoter/director details, and LATEST financial results (latest audited FY and latest projected/current FY) for the company: "{company_name}".
        Context/Additional Prompt: {user_prompt}
        
        IMPORTANT INSTRUCTIONS:
        1. Search the web for "{company_name}" annual report, MCA/CIN registration, screener/financials, latest revenue, net profit (PAT), depreciation, debt, and recent/ongoing projects as of {current_year}.
        2. ALL monetary numeric fields MUST be expressed in **Crores INR** (e.g. if revenue is Rs. 150 Crores, write 150.0; if Rs. 25,000 Crores, write 25000.0; do NOT write raw Rupees like 1500000000).
        3. Populate BOTH the company profile fields AND the financial statement fields (`audited_fy25_revenue`, `audited_fy25_pat`, `audited_fy25_depr`, `projected_fy26_revenue`, `projected_fy26_pat`, `projected_fy26_depr`) with the most recent audited and projected/trailing figures found.
        
        Generate a complete credit proposal JSON object matching this exact structure:
        {{
            "company_name": "...",
            "constitution": "Private Limited Company" (or "Public Limited Company", "Limited Liability Partnership (LLP)", "Proprietorship", "Partnership Firm"),
            "industry": "Manufacturing" (or "Real Estate Development", "Healthcare & Hospitals", "Hotel & Hospitality", "Solar Energy IPP", "Logistics & Warehouse"),
            "reg_number": "Latest CIN / Registration number if found",
            "inc_date": "YYYY-MM-DD",
            "promoter_details": [
                {{
                    "name": "...",
                    "age": 45,
                    "equity_percentage": 50,
                    "net_worth": 10.0
                }}
            ],
            "business_overview": "Detailed overview including latest business operations and milestones",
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
        
        Return ONLY valid JSON. Do not include markdown formatting or backticks.
        """

        try:
            logger.info(f"Sending autofill request to Gemini ({DEFAULT_GEMINI_MODELS[0]}) for: {company_name}")
            txt = self._call_gemini(prompt, use_search=True, temperature=0.2)
            if txt:
                logger.info(f"Gemini raw response text length: {len(txt)}")
                parsed = self._extract_json(txt)
                if isinstance(parsed, dict) and parsed:
                    return parsed
            logger.error("All Gemini models failed or returned empty JSON for autofill")
            return {}
        except Exception as e:
            logger.error(f"Gemini autofill API error: {e}")
            return {}

ai_service = AIService()
