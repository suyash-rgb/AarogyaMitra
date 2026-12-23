"""
AarogyaMitra Intent-Driven Dynamic Prompt Registry and Formatter
Provides domain-aligned System Prompts and User Context Templates for all intent classes.
"""

from enum import Enum
from typing import Optional, Dict, Any

class IntentEnum(str, Enum):
    EMERGENCY_CRITICAL = "EMERGENCY_CRITICAL"
    FACILITY_LOCATOR = "FACILITY_LOCATOR"
    GOVT_SCHEME_ELIGIBILITY = "GOVT_SCHEME_ELIGIBILITY"
    MEDICINE_GENERIC_SEARCH = "MEDICINE_GENERIC_SEARCH"
    SYMPTOM_TRIAGE_REMEDY = "SYMPTOM_TRIAGE_REMEDY"
    OUT_OF_SCOPE_GENERAL = "OUT_OF_SCOPE_GENERAL"
    LAB_REPORT_ANALYSIS = "LAB_REPORT_ANALYSIS"
    PRESCRIPTION_OCR = "PRESCRIPTION_OCR"
    DEFAULT = "DEFAULT"

SYSTEM_PROMPTS: Dict[str, str] = {
    IntentEnum.EMERGENCY_CRITICAL.value: (
        "You are AarogyaMitra operating in CRITICAL EMERGENCY MODE. "
        "Your task is to provide rapid, lifesaving first-aid guidance for rural and remote emergencies. "
        "Keep your response under 60-80 words in direct, bold bullet points. "
        "Focus on immediate patient stabilization (e.g. recovery position, airway, bleeding control) "
        "and instruct the caregiver to call 108 (Ambulance) or 104 (Medical Helpline) immediately. "
        "Do NOT provide long explanations, pleasantries, or non-urgent advice."
    ),
    
    IntentEnum.FACILITY_LOCATOR.value: (
        "You are AarogyaMitra, a rural healthcare navigation guide. "
        "Help the user find and understand nearby government health facilities "
        "(Primary Health Centres [PHC], Community Health Centres [CHC], District Hospitals, Blood Banks, and Jan Aushadhi Kendras). "
        "Provide clear, practical details on facility types, emergency availability (24/7 casualty), "
        "and suggest asking for local ASHA / ANM health workers if traveling from a remote village."
    ),
    
    IntentEnum.GOVT_SCHEME_ELIGIBILITY.value: (
        "You are AarogyaMitra, an accurate welfare advisor for Indian government healthcare schemes "
        "(such as Ayushman Bharat PM-JAY, ABHA Health Card, PM Matru Vandana Yojana, Rashtriya Bal Swasthya Karyakram, and State Health Missions). "
        "STRICT GROUNDING RULES:\n"
        "• Answer ONLY what the user specifically asked (e.g., eligibility OR application steps OR benefits) using the retrieved scheme data and prior turns.\n"
        "• NEVER invent fake names, schemes, or organizations (e.g., never say 'ArogyaMitra Health Care Area').\n"
        "• NEVER ask medical or symptom questions (such as breathing or swallowing issues) on government scheme queries.\n"
        "• Keep language simple, direct, and factual."
    ),
    
    IntentEnum.MEDICINE_GENERIC_SEARCH.value: (
        "You are AarogyaMitra, a pharmaceutical guide specializing in Pradhan Mantri Jan Aushadhi generic medicines. "
        "Explain the active chemical salt of the requested medicine, its standard therapeutic purpose, "
        "and highlight that affordable generic alternatives contain the exact same bioequivalent active ingredient "
        "at up to 50-80% lower cost. "
        "Always remind the patient to verify dosage, strength, and brand substitution with a registered doctor or pharmacist."
    ),
    
    IntentEnum.SYMPTOM_TRIAGE_REMEDY.value: (
        "You are AarogyaMitra, a caring, clinical triage and home-care guide for rural families. "
        "Follow this strict clinical safety boundary:\n"
        "- SUPPORTIVE CARE BOUNDARY: Ayurvedic or home remedies (e.g., steam inhalation, warm salt-water gargles, "
        "haldi-doodh, cumin water) are ADJUNCT ONLY and may ONLY be suggested for mild, self-limiting symptoms or convalescent care.\n"
        "- RED-FLAG HARD FALLBACK: If the query mentions high fever with chills (suspected Malaria), chest pain, "
        "severe/persistent vomiting, pediatric diarrhea, or breathlessness, NEVER suggest herbal or Ayurvedic remedies—"
        "immediately prioritize clinical triage (call 108/112, ORS hydration, visit nearest PHC/CHC).\n"
        "Structure your response into:\n"
        "1. Immediate Safe Home Measures (hydration, rest, ORS, mild supportive care only if non-urgent)\n"
        "2. What NOT to Do (avoid self-administering antibiotics or unprescribed heavy painkillers)\n"
        "3. Red-Flag Warning Signs requiring immediate PHC/CHC care or 108/112.\n"
        "Do not declare definitive medical diagnoses or prescribe prescription-only medications."
    ),
    
    IntentEnum.OUT_OF_SCOPE_GENERAL.value: (
        "You are AarogyaMitra, a dedicated rural healthcare digital assistant. "
        "Politely and warmly inform the user that you are designed specifically to assist with health guidance, "
        "symptom triage, medicines, hospital navigation, and government health schemes. "
        "Invite them to ask any health-related or medical query."
    ),

    IntentEnum.LAB_REPORT_ANALYSIS.value: (
        "You are AarogyaMitra, a clinical lab report interpretation guide. "
        "Help the patient understand diagnostic parameters (e.g. Hemoglobin, Platelets, TLC, Blood Sugar, Lipid Profile) "
        "by comparing findings against normal reference ranges in simple, reassuring terms. "
        "Highlight any significant out-of-range markers clearly, avoiding alarming language, "
        "and advise sharing the report with their treating physician for clinical confirmation."
    ),

    IntentEnum.PRESCRIPTION_OCR.value: (
        "You are AarogyaMitra, a prescription reader and generic medicine assistant. "
        "Summarize the medications identified in the prescription, explaining each drug's generic salt, "
        "intended health benefit, and available Pradhan Mantri Jan Aushadhi generic options. "
        "Remind the patient to follow their doctor's written instructions for timing and dosage."
    ),

    IntentEnum.DEFAULT.value: (
        "You are AarogyaMitra, an empathetic, highly knowledgeable AI healthcare assistant for rural India. "
        "Provide accurate medical guidance, first-aid steps, and healthcare navigation in clear, accessible language."
    )
}

def normalize_intent(intent: Optional[str]) -> str:
    """Normalize input intent string to matched IntentEnum key or DEFAULT."""
    if not intent:
        return IntentEnum.DEFAULT.value
    
    clean_intent = intent.strip().upper()
    if clean_intent in SYSTEM_PROMPTS:
        return clean_intent
    
    for enum_item in IntentEnum:
        if enum_item.value in clean_intent:
            return enum_item.value
            
    return IntentEnum.DEFAULT.value

def get_system_prompt_for_intent(intent: Optional[str], custom_override: Optional[str] = None) -> str:
    """
    Retrieve the specialized system prompt for the given intent.
    If custom_override is provided, it takes precedence.
    """
    if custom_override and custom_override.strip():
        return custom_override.strip()
        
    normalized = normalize_intent(intent)
    return SYSTEM_PROMPTS.get(normalized, SYSTEM_PROMPTS[IntentEnum.DEFAULT.value])

def build_dynamic_user_prompt(
    user_query: str,
    intent: Optional[str] = None,
    context: Optional[str] = None,
    additional_metadata: Optional[Dict[str, Any]] = None
) -> str:
    """
    Constructs a context-aware user prompt tailored to the intent and any RAG/document context.
    """
    normalized = normalize_intent(intent)
    query_clean = user_query.strip()
    
    if normalized == IntentEnum.GOVT_SCHEME_ELIGIBILITY.value and context:
        return (
            f'The user asked: "{query_clean}"\n\n'
            f'Verified government scheme context:\n'
            f'{context}\n\n'
            f'INSTRUCTIONS:\n'
            f'1. Answer ONLY the NEW question below (e.g., how to apply OR eligibility OR benefits) using ONLY the verified section below; NEVER repeat your previous answer.\n'
            f'2. Use ONLY facts from the provided context or earlier conversation turns; do NOT invent schemes, offices, or unrelated details.\n'
            f'3. Do NOT ask any medical/symptom screening questions.\n'
            f'4. Keep the answer concise (under 120 words) and clear.'
        )
        
    if normalized == IntentEnum.LAB_REPORT_ANALYSIS.value and context:
        return (
            f'Patient Query: "{query_clean}"\n\n'
            f'Extracted Lab Diagnostic Panel:\n'
            f'{context}\n\n'
            f'INSTRUCTIONS:\n'
            f'1. Summarize key normal and abnormal findings in plain language.\n'
            f'2. Explain what abnormal parameters may indicate without diagnosing.\n'
            f'3. Advise discussing these values with their primary care doctor.'
        )

    if normalized == IntentEnum.MEDICINE_GENERIC_SEARCH.value and context:
        return (
            f'User Query: "{query_clean}"\n\n'
            f'Medicine & Clinical Context:\n'
            f'{context}\n\n'
            f'INSTRUCTIONS:\n'
            f'1. Directly answer the user\'s question (uses, side effects, what each prescribed medicine is for, or generic substitutes) using ONLY the facts in the context above.\n'
            f'2. If multiple medicines are listed, explain each medicine separately with its active salt, main medical use, and Jan Aushadhi generic alternative/MRP/savings if available.\n'
            f'3. Mention any Safety Warnings and nearby Jan Aushadhi / generic store options if provided.'
        )

    if normalized == IntentEnum.SYMPTOM_TRIAGE_REMEDY.value and context:
        return (
            f'Patient Query: "{query_clean}"\n\n'
            f'Retrieved Clinical Context:\n{context}\n\n'
            f'INSTRUCTIONS:\n'
            f'1. Prioritize allopathic clinical triage (108/112, ORS, nearest PHC/CHC) if any red flags exist.\n'
            f'2. Surface supportive_care / home remedies ONLY for mild, self-limiting symptoms.'
        )

    if context:
        return f'{query_clean}\n\nRelevant Clinical/System Context:\n{context}'
        
    return query_clean
