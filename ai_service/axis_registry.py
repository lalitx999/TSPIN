"""
ทะเบียน A1–A39 ชุดเดียวของระบบ: เลข ชื่อ ชนิดหลักฐาน และความสัมพันธ์ระหว่างค่าตรวจ/อาการกับแกน

ไฟล์นี้ไม่พึ่ง Django เพื่อให้ทั้ง EMR และ AI service ใช้ค่าชุดเดียวกัน
ยังไม่มีกฎให้คะแนนที่แพทย์อนุมัติ ห้ามนำความสัมพันธ์ในไฟล์นี้ไปสร้างคะแนนหรือจัดอันดับความรุนแรง
"""

REGISTRY_VERSION = "tspi-core-registry-2026-09-30"

OFFICIAL_39_AXES = {
    1: "Systemic Inflammatory Load",
    2: "Immune Homeostasis",
    3: "Pathogen Defense",
    4: "Post-Infectious Persistence",
    5: "Glucose–Insulin Regulation",
    6: "Lipid–Lipotoxicity",
    7: "Nutrient Sensing (AMPK–mTOR)",
    8: "Mitochondrial Network",
    9: "Oxidative Stress & Redox Balance",
    10: "Proteostasis–Autophagy–Lysosome",
    11: "DNA Repair & Genomic Stability",
    12: "Epigenetic-Gene Regulation",
    13: "Longevity Signaling (SIRT–FOXO–IGF)",
    14: "Senescence & SASP",
    15: "Detoxification Capacity",
    16: "Digestive–Absorptive Function",
    17: "Microbiome Ecology",
    18: "Gut Barrier & Mucosal Integrity",
    19: "Colon Biofilm & Mucosal Burden",
    20: "Endothelial Function",
    21: "Vascular Remodeling & Microcirculation",
    22: "Thrombosis–Hemostasis",
    23: "Hemodynamics & Arterial Elasticity",
    24: "Wound Healing",
    25: "Fibrosis & ECM Remodeling",
    26: "Stem Cell & Hematopoiesis",
    27: "Glycation / Carbonyl Stress",
    28: "Muscle Protein Turnover",
    29: "Bone Remodeling",
    30: "Connective Tissue Integrity",
    31: "Female Hormone Network",
    32: "Male Androgen",
    33: "Thyroid–Adrenal–Growth",
    34: "Neuro–Sleep–Stress–Brain Clearance",
    35: "Visceral Organ Functional Reserve",
    36: "Oncology",
    37: "Oncologic Cell Fate",
    38: "Tumor Microenvironment & Metastatic Dynamics",
    39: "Genomic Regulation Homeostasis"
}

# แกนที่อาการอย่างเดียวยังสรุปไม่ได้ ต้องมีการตรวจวัดโดยตรง
HYPOTHESIS_AXES = {8, 16, 17, 19, 25, 28, 30, 34}

# แกนที่มีปัจจัยกวนสูง สรุปได้แค่ระดับ "สงสัย"
CLINICAL_INFERENCE_AXES = {27, 33}

# มีหลักฐานทางคลินิกได้ แต่ยังไม่มีสูตรคะแนนที่อนุมัติ
EVIDENCE_PRESENT_NO_SCORING_RULE_AXES = {35, 37, 38}

MARKER_AXIS_RELATIONS = {
    "fbs_high": [
        {"axis": 5, "relation_type": "DIRECT_SCORING", "note": "FBS > 125 mg/dL"},
        {"axis": 27, "relation_type": "SUPPORTING", "note": "Hyperglycemia is glycation risk context, not a direct glycation marker"},
    ],
    "fbs_prediabetic": [
        {"axis": 5, "relation_type": "DIRECT_SCORING", "note": "FBS 100-125 mg/dL"},
    ],
    "fbs_low": [
        {"axis": 5, "relation_type": "DIRECT_SCORING", "note": "FBS < 70 mg/dL"},
    ],
    "hba1c_high": [
        {"axis": 5, "relation_type": "DIRECT_SCORING", "note": "HbA1c > 6.5%"},
        {"axis": 27, "relation_type": "SUPPORTING", "note": "Chronic hyperglycemia supports glycation risk context"},
    ],
    "hba1c_prediabetic": [
        {"axis": 5, "relation_type": "DIRECT_SCORING", "note": "HbA1c 5.7-6.5%"},
    ],
    "anemia": [
        {"axis": 26, "relation_type": "DIRECT_SCORING", "note": "Hb/Hct/MCV below threshold"},
        {"axis": 1, "relation_type": "SUPPORTING", "note": "Anemia workup often co-occurs with inflammatory load"},
    ],
    "doppler_atherosclerotic": [
        {"axis": 20, "relation_type": "DIRECT_SCORING", "note": "Doppler plaque/stenosis finding"},
        {"axis": 21, "relation_type": "DIRECT_SCORING", "note": "Doppler plaque/stenosis finding"},
        {"axis": 23, "relation_type": "SUPPORTING", "note": "Vascular finding supports hemodynamic context"},
    ],
    "symptom_fatigue": [
        {"axis": 8, "relation_type": "NON_SCORING", "note": "Fatigue is HYPOTHESIS-only context, not a direct mitochondrial measurement (ans.txt A8 lock)"},
        {"axis": 33, "relation_type": "CONFOUNDED", "note": "Fatigue is confounded by many systemic causes; non-scoring for A33 (ans.txt A33 lock)"},
    ],
    "symptom_constipation": [
        {"axis": 16, "relation_type": "SUPPORTING", "note": "Reported bowel symptom"},
        {"axis": 17, "relation_type": "NON_SCORING", "note": "Microbiome ecology needs stool analysis; symptom alone is HYPOTHESIS"},
        {"axis": 19, "relation_type": "NON_SCORING", "note": "Colon biofilm burden needs direct testing; symptom alone is HYPOTHESIS"},
    ],
    "symptom_sleep_stress": [
        {"axis": 34, "relation_type": "NON_SCORING", "note": "Self-reported sleep/stress symptom is HYPOTHESIS-only for this axis"},
    ],
    "symptom_joint_pain": [
        {"axis": 1, "relation_type": "SUPPORTING", "note": "Reported joint/muscle pain"},
        {"axis": 28, "relation_type": "NON_SCORING", "note": "Muscle protein turnover needs direct measurement; symptom alone is HYPOTHESIS"},
        {"axis": 30, "relation_type": "NON_SCORING", "note": "Connective tissue integrity needs direct evidence; symptom alone is HYPOTHESIS"},
    ],
    "symptom_bone_pain": [
        {"axis": 29, "relation_type": "SUPPORTING", "note": "Bone pain / bone metastasis → A29 Bone Remodeling (not A30)"},
    ],
    "bone_metastasis": [
        {"axis": 29, "relation_type": "SUPPORTING", "note": "Bone destruction/resorption → A29 Bone Remodeling per canonical mapping"},
    ],
    "alp_elevated": [
        {"axis": 29, "relation_type": "SUPPORTING", "note": "ALP elevation is osteoblast/bone marker → A29"},
    ],
    "disease_history_t2dm": [
        {"axis": 5, "relation_type": "CONFOUNDED",
         "note": "T2DM history = known_disease_context only; current A5 severity requires current FBS/HbA1c"},
        {"axis": 27, "relation_type": "CONFOUNDED",
         "note": "T2DM history ≠ current glycation severity; requires current HbA1c/AGE markers for A27"},
    ],
    "symptom_gi": [
        {"axis": 16, "relation_type": "SUPPORTING", "note": "Reported bloating or bowel change"},
        {"axis": 17, "relation_type": "NON_SCORING", "note": "Microbiome ecology needs stool analysis; symptom alone is HYPOTHESIS"},
    ],
    "tg_hdl_high": [
        {"axis": 6, "relation_type": "DIRECT_SCORING", "note": "TG/HDL ratio > 2.5"},
    ],
    "hscrp_high": [
        {"axis": 1, "relation_type": "DIRECT_SCORING", "note": "hsCRP > 3.0 mg/L"},
    ],
    "il6_high": [
        {"axis": 1, "relation_type": "DIRECT_SCORING", "note": "IL-6 > 5.0 pg/mL"},
    ],
    "insulin_high": [
        {"axis": 5, "relation_type": "DIRECT_SCORING", "note": "Fasting insulin > 10 uIU/mL"},
    ],
    "homair_high": [
        {"axis": 5, "relation_type": "DIRECT_SCORING", "note": "HOMA-IR > 2.0"},
    ],
}


def canonical_name(axis_id: int) -> str:
    return OFFICIAL_39_AXES[int(axis_id)]


def axis_code(axis_id: int) -> str:
    return f"A{int(axis_id)}"
