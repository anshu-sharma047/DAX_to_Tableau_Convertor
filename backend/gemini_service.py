"""Optional Gemini fallback for complex DAX expressions."""
from __future__ import annotations
import os
import re
from pydantic import BaseModel, Field


class GeminiConversion(BaseModel):
    tableau: str = Field(description="The equivalent Tableau calculated field expression only, without markdown fences.")
    explanation: str = Field(description="Brief explanation of the translation and semantic differences.")
    warnings: list[str] = Field(description="Assumptions, missing context, or semantic differences to review.")


def gemini_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def convert_with_gemini(expression: str, table_name: str = "", calculated_field_name: str = "", model_context: str = "") -> dict:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("This expression needs AI assistance, but GEMINI_API_KEY is not configured. Add it to your .env file or simplify the expression.")

    # Import lazily so the app still runs without the Gemini package/key for local rules.
    from google import genai
    from google.genai import types

    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    client = genai.Client(api_key=api_key)
    prompt = f"""You are an expert in Microsoft Power BI DAX and Tableau calculated fields.
Translate the DAX expression into the closest semantically equivalent Tableau calculated field.

Strict requirements:
- Preserve every column name, field name, and business meaning verbatim; do not invent or rename identifiers.
- Use Tableau field syntax ([Field]) without Power BI table qualifiers unless disambiguation is noted in warnings.
- Do not claim equivalence if DAX filter context, row context, relationships, or time-intelligence semantics cannot be inferred.
- Inline VAR/RETURN logic and use Tableau LOD expressions (FIXED/INCLUDE/EXCLUDE) or table calculations only when required.
- Return only a structured response matching the schema. Put uncertainties and assumptions in warnings.
- Never add markdown fences to the tableau property.

Calculated field name: {calculated_field_name or '(not provided)'}
Source table context: {table_name or '(not provided)'}
Model / Tableau view context: {model_context or '(not provided)'}

DAX expression:
{expression}
"""
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=GeminiConversion,
            temperature=0.1,
        ),
    )
    if not response.text:
        raise RuntimeError("Gemini returned an empty response. Please retry or review the expression.")
    parsed = GeminiConversion.model_validate_json(response.text)
    tableau = re.sub(r"^```(?:tableau)?\s*|\s*```$", "", parsed.tableau.strip(), flags=re.I)

    # Post-check identifiers: flag, never silently rewrite, missing source identifiers.
    source_fields = set(re.findall(r"\[([^\]]+)\]", expression))
    output_fields = set(re.findall(r"\[([^\]]+)\]", tableau))
    missing = sorted(source_fields - output_fields)
    warnings = list(parsed.warnings)
    if missing:
        warnings.append("Review identifier preservation: these DAX field references were not found verbatim in the Tableau output: " + ", ".join(missing))
    return {"tableau": tableau, "explanation": parsed.explanation, "warnings": warnings, "method": "gemini-fallback"}
