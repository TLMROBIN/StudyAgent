from __future__ import annotations


SUBJECTS: tuple[str, ...] = (
    "语文",
    "数学",
    "英语",
    "物理",
    "化学",
    "生物",
    "政治",
    "历史",
    "地理",
)
SUBJECT_SET = frozenset(SUBJECTS)
DIRECT_IMAGE_SUBJECT_GUIDANCE = {
    "数学": "保留根号、绝对值和分段条件；记录坐标轴、刻度、点名、图形与标记关系。",
    "物理": "保留物理量、单位和方向；记录坐标轴、方向箭头和电路连接。",
    "化学": "保留化学式的上下标、电荷、系数、反应箭头和反应条件；记录装置的连接及标注。",
    "生物": "保留基因型、遗传符号和图表数据；记录实验组别、结构标注及示意图关系。",
    "地理": "保留地图的方向、图例、比例尺、等值线和地名；记录图表坐标轴、单位及刻度。",
}


def is_valid_subject(subject: str | None) -> bool:
    return isinstance(subject, str) and subject in SUBJECT_SET
