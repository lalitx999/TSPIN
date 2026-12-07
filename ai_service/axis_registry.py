"""
ทะเบียน A1–A39 ชุดเดียวของระบบ: เลข ชื่อ ชนิดหลักฐาน และความสัมพันธ์ระหว่างค่าตรวจ/อาการกับแกน

ไฟล์นี้ไม่พึ่ง Django เพื่อให้ทั้ง EMR และ AI service ใช้ค่าชุดเดียวกัน
ยังไม่มีกฎให้คะแนนที่แพทย์อนุมัติ ห้ามนำความสัมพันธ์ในไฟล์นี้ไปสร้างคะแนนหรือจัดอันดับความรุนแรง
"""

REGISTRY_VERSION = "tspi-axes-pdf-master-2026-11-25"

# ชื่อตาม "39_axes_verified_PDF_master.xlsx" ที่แพทย์ส่งมา 2026-11-25 (ยึด PDF ต้นฉบับ "39 แกน 12 โดเมน")
# แก้ชื่อหรือย้ายเลขแกนต้องได้รับอนุมัติจากแพทย์ เพราะคะแนนที่บันทึกไว้อ้างความหมายตามเลขแกน
OFFICIAL_39_AXES = {
    1: "Systemic Inflammatory Load",
    2: "Immune Homeostasis",
    3: "Pathogen Defense (Host Defense)",
    4: "Post-Infectious Persistence",
    5: "Glucose–Insulin Regulation",
    6: "Lipid–Lipotoxicity",
    7: "Nutrient Sensing (AMPK–mTOR)",
    8: "Mitochondrial Network",
    9: "Oxidative Stress",
    10: "Proteostasis–Autophagy–Lysosome",
    11: "DNA Repair & Genomic Stability",
    12: "Epigenetic-Gene Regulation",
    13: "Longevity Signaling (SIRT–FOXO–IGF)",
    14: "Senescence & SASP",
    15: "Detoxification & Cellular Defense",
    16: "Digestive–Absorptive",
    17: "Microbiome Ecology",
    18: "Gut Barrier & Mucosal Integrity",
    19: "Colon Biofilm & Mucosal Burden",
    20: "Endothelial Function",
    21: "Vascular Remodeling & Microcirculation",
    22: "Thrombosis–Hemostasis",
    23: "Hemodynamics & Arterial Elasticity",  # หมายเหตุ CSV: Axis 12 มีข้อความ D. Hemostasis & Hemorrhage Control ปะปนในต้นฉบับ — คงไว้ที่ Axis 12 ตามต้นฉบับและทำเครื่องหมายรอยืนยัน ไม่ย้ายมา Axis 22 โดยพลการ
    24: "Wound Healing (Internal + External)",
    25: "Fibrosis & ECM Remodeling",
    26: "Stem Cell & Hematopoiesis",
    27: "Glycation / Carbonyl Stress (AGE)",
    28: "Muscle Protein Turnover",
    29: "Bone Remodeling",
    30: "Connective Tissue Integrity",
    31: "Female Hormone",
    32: "Male Androgen",
    33: "Thyroid–Adrenal–Growth",
    34: "Neuro–Sleep–Stress–Brain Clearance (Meta-Axis)",
    35: "Organ Resilience & Functional Reserve (Organ Meta-Axis)",
    36: "Local Organ & Tissue Interface",
    37: "Oncologic Cell Fate",
    38: "Tumor Microenvironment & Metastatic Dynamics",
    39: "Genomic Regulation Homeostasis",
}

OFFICIAL_12_DOMAINS = {
    1: "Immune–Infection Governance",
    2: "Metabolic–Energy Core",
    3: "Genomic Programming",
    4: "Detoxification & Cellular clearance",
    5: "Digestive–Gut Ecosystem",
    6: "Vascular–Circulation",
    7: "Repair–Regeneration",
    8: "Musculoskeletal & Structural Integrity",
    9: "Endocrine Network",
    10: "Neurological",
    11: "Organ Axis",
    12: "Oncology & System-Level Regulation",
}

# ชื่อหัวข้อ Domain ที่ปรากฏในตาราง 4 CSVs (กรณีต่างจาก PDF master ของ EMR ใช้เทียบอ้างอิงเท่านั้น)
CSV_DOMAIN_TITLES = {
    4: "Detoxification & Cellular Defense",
    10: "Neurological Regulation",
    11: "Organ Resilience",
}

# ชื่อแกนในตาราง CSV ที่ต่างจาก PDF master จนเทียบแบบมี/ไม่มีคำต่อท้ายไม่ได้ (ใช้เป็นชื่อเรียกอื่นตอนตรวจเท่านั้น)
# ชื่อหลักทุกที่ในระบบ (รวมผังที่ส่งให้ AI) ใช้ OFFICIAL_39_AXES — ดู ai_service/cdss/brain.py canonicalize_domain_axis_map
CSV_AXIS_TITLES = {
    15: "Detoxification Capacity",
    35: "Visceral Organ Functional Reserve",
}

# แกนแรกและแกนสุดท้ายของแต่ละโดเมน
DOMAIN_AXIS_RANGES = {
    1: (1, 4),
    2: (5, 10),
    3: (11, 14),
    4: (15, 15),
    5: (16, 19),
    6: (20, 23),
    7: (24, 27),
    8: (28, 30),
    9: (31, 33),
    10: (34, 34),
    11: (35, 36),
    12: (37, 39),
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


def axis_label(axis_id: int) -> str:
    return f"Axis {int(axis_id)}: {canonical_name(axis_id)}"


def domain_of(axis_id: int) -> int:
    for domain_id, (first, last) in DOMAIN_AXIS_RANGES.items():
        if first <= int(axis_id) <= last:
            return domain_id
    raise KeyError(axis_id)


def domain_axes(domain_id: int) -> list:
    first, last = DOMAIN_AXIS_RANGES[int(domain_id)]
    return list(range(first, last + 1))
