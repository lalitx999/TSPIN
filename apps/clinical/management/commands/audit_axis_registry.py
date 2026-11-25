"""
ตรวจคะแนน 39 แกนที่บันทึกไว้ก่อนเปลี่ยนทะเบียนชื่อแกน (2026-11-25) แบบอ่านอย่างเดียว

ก่อนวันนั้น EMR ใช้ชื่อแกนอีกชุด ซึ่งเลขเดียวกันอาจหมายถึงคนละเรื่อง เช่น A26 เคยเป็นเรื่องกระดูก
คำสั่งนี้นับว่ามีคะแนนเก่าในแกนที่ความหมายเปลี่ยนกี่ระเบียน เพื่อให้แพทย์ตัดสินใจ
ไม่แสดงชื่อคนไข้หรือค่าคะแนน และไม่แก้ข้อมูลใด ๆ

    python manage.py audit_axis_registry
"""

from django.core.management.base import BaseCommand
from django.db.models import Max, Min, Q

from ai_service.axis_registry import OFFICIAL_39_AXES, REGISTRY_VERSION

# ชื่อชุดเดิมของ EMR ก่อน 2026-11-25 เก็บไว้เพื่ออธิบายว่าคะแนนเก่าอาจถูกให้ตามความหมายใด
# เฉพาะแกนที่ตารางของแพทย์ระบุว่า "ชื่อหรือความหมายต่าง" (แกนที่ต่างแค่ชื่อย่อไม่อยู่ในนี้)
PREVIOUS_EMR_MEANINGS = {
    2: "Innate & Adaptive Immune Balance",
    3: "Immune Senescence & Exhaustion",
    4: "Chronic Latent Infection Burden",
    6: "Lipid Metabolism & Transport",
    7: "Metabolic Flexibility & Energy Allocation",
    9: "Bioenergetic & Redox Coupling",
    10: "Metabolic Organ Cross-talk",
    12: "Epigenetic Programming",
    13: "Telomere Dynamics",
    16: "Upper GI & Digestive Capacity",
    17: "Intestinal Barrier Integrity",
    18: "Microbiome Diversity & Ecology",
    19: "Gut–Immune–Systemic Axis",
    21: "Arterial Stiffness & Vascular Compliance",
    22: "Tissue Perfusion & Oxygenation",
    23: "Lymphatic Drainage & Fluid Homeostasis",
    24: "Extracellular Matrix Dynamics",
    25: "Wound Healing & Fibrogenic Balance",
    26: "Bone Remodeling & Mineral Homeostasis",
    27: "Stem Cell Niche & Regenerative Capacity",
    28: "Skeletal Muscle Mass & Quality",
    29: "Neuromuscular Junction & Motor Unit Integrity",
    35: "Visceral Organ Functional Reserve",
    36: "Oncology",
}


class Command(BaseCommand):
    help = "นับคะแนนแกนเก่าในแกนที่ความหมายเปลี่ยน (อ่านอย่างเดียว ไม่แสดงข้อมูลคนไข้)"

    def handle(self, *args, **options):
        from clinical.models import AnalysisRecord, BiologicalRecord

        self.stdout.write(f"ทะเบียนแกนปัจจุบัน: {REGISTRY_VERSION}")
        records = BiologicalRecord.objects.filter(is_deleted=False)
        self.stdout.write(f"BiologicalRecord ที่ยังใช้งาน: {records.count()} ระเบียน")

        changed_any = Q()
        rows = []
        for axis_id, old_name in PREVIOUS_EMR_MEANINGS.items():
            field = f"axis_{axis_id}"
            has_value = Q(**{f"{field}__isnull": False})
            changed_any |= has_value
            count = records.filter(has_value).count()
            if count:
                rows.append((axis_id, count, old_name))

        affected = records.filter(changed_any)
        if not rows:
            self.stdout.write(self.style.SUCCESS("ไม่มีคะแนนเก่าในแกนที่ความหมายเปลี่ยน"))
        else:
            span = affected.aggregate(first=Min("record_date"), last=Max("record_date"))
            self.stdout.write(self.style.WARNING(
                f"มี {affected.count()} ระเบียน ({affected.values('patient').distinct().count()} คนไข้) "
                f"ที่มีคะแนนในแกนที่ความหมายเปลี่ยน บันทึกช่วง {span['first']:%Y-%m-%d} ถึง {span['last']:%Y-%m-%d}"
            ))
            for axis_id, count, old_name in rows:
                self.stdout.write(
                    f"  A{axis_id}: {count} ระเบียน | เดิม \"{old_name}\" -> ตอนนี้ \"{OFFICIAL_39_AXES[axis_id]}\""
                )

        snapshots = AnalysisRecord.objects.filter(is_deleted=False)
        self.stdout.write(
            f"AnalysisRecord (สำเนาคะแนนแช่แข็งในรายงาน): {snapshots.count()} ระเบียน "
            f"รายงานเหล่านี้แสดงชื่อแกนตามทะเบียนปัจจุบัน แพทย์ควรตรวจก่อนพิมพ์ซ้ำ"
        )
