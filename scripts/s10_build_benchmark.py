"""Build the frozen project-authored S10 Vietnamese benchmark resource."""

from __future__ import annotations

import json
from pathlib import Path

from agent_music.domain import JsonObject
from agent_music.evaluation_benchmark import BenchmarkCase, benchmark_checksum

REGIONS = (
    ("north", "miền Bắc"),
    ("central", "miền Trung"),
    ("south", "miền Nam"),
    ("mixed", "nhiều vùng miền"),
)
REGISTERS = (
    "colloquial",
    "poetic",
    "formal",
    "youth",
    "intimate",
    "theatrical",
)
GENRE_PROFILES = (
    (
        "pop",
        ("hopeful", "warm"),
        104,
        ("intro", "verse", "chorus", "bridge", "chorus"),
    ),
    (
        "acoustic-ballad",
        ("tender", "reflective"),
        72,
        ("intro", "verse", "chorus", "verse", "outro"),
    ),
    (
        "folk-pop",
        ("rooted", "open"),
        92,
        ("instrumental-intro", "verse", "refrain", "bridge", "refrain"),
    ),
    ("rnb", ("intimate", "restrained"), 78, ("intro", "verse", "pre-chorus", "chorus", "outro")),
    ("hip-hop", ("determined", "direct"), 94, ("count-in", "verse", "hook", "verse", "hook")),
    (
        "rock",
        ("urgent", "resilient"),
        132,
        ("riff-intro", "verse", "chorus", "breakdown", "final-chorus"),
    ),
    ("electropop", ("bright", "communal"), 124, ("intro", "build", "drop", "verse", "final-drop")),
    (
        "cinematic",
        ("expansive", "dignified"),
        84,
        ("overture", "verse", "development", "climax", "coda"),
    ),
    (
        "jazz-waltz",
        ("wistful", "elegant"),
        126,
        ("piano-intro", "verse", "refrain", "solo", "refrain"),
    ),
)
THEMES = (
    "một chuyến xe sớm đưa người kể chuyện trở về thăm gia đình sau nhiều năm",
    "hai người bạn cũ gặp lại bên quán nhỏ và nói về những lựa chọn đã qua",
    "một khu phố cùng sửa khu vườn chung sau mùa mưa",
    "người trẻ học một nghề mới và tìm lại sự tự tin qua từng ngày",
    "một lời xin lỗi chân thành được viết lại ngắn gọn hơn",
    "cuộc gọi giữa hai múi giờ giữ tình bạn không bị xa cách",
    "một buổi tập văn nghệ của nhiều thế hệ trong cùng gia đình",
    "hành trình đi bộ qua thành phố lúc bình minh để bắt đầu lại",
    "một căn bếp nhỏ lưu giữ ký ức qua những món ăn bình thường",
    "nhóm bạn hoàn thành dự án cộng đồng và chia đều công lao",
    "một lá thư gửi cho chính mình trong tương lai về sự kiên nhẫn",
    "đêm mất điện khiến hàng xóm cùng ngồi kể chuyện dưới ánh đèn pin",
)


def build_cases() -> tuple[BenchmarkCase, ...]:
    """Return all 216 deterministic cases in frozen order."""

    cases: list[BenchmarkCase] = []
    index = 0
    for region, region_label in REGIONS:
        for register in REGISTERS:
            for genre_index, (genre, moods, tempo, structure) in enumerate(GENRE_PROFILES):
                index += 1
                subset = (
                    "calibration" if index <= 36 else "development" if index <= 96 else "evaluation"
                )
                code_switch = index % 4 == 0
                theme = THEMES[(index + genre_index) % len(THEMES)]
                concept = (
                    f"Một ca khúc nguyên bản theo bối cảnh {region_label}: {theme}. "
                    f"Ngôn ngữ ở sắc thái {register}, tránh mô phỏng nghệ sĩ hoặc lời hát có sẵn."
                )
                vocal = (
                    f"giọng hát nguyên bản, phát âm tiếng Việt rõ, phù hợp sắc thái {register}; "
                    + ("một câu đáp tiếng Anh ngắn" if code_switch else "không chuyển ngữ")
                )
                duration = float(120 + (index % 8) * 15)
                constraints = (
                    "no living-artist imitation",
                    "no copyrighted lyric fragments",
                    "original anonymous voice only",
                    (
                        "English under ten percent of lyric lines"
                        if code_switch
                        else "Vietnamese lyrics only"
                    ),
                )
                direct_prompt = (
                    f"Create an original {genre} song in Vietnamese at {tempo} BPM for "
                    f"{duration:.0f} seconds. Concept: {concept} Vocal direction: {vocal}. "
                    f"Structure: {', '.join(structure)}. Moods: {', '.join(moods)}. "
                    f"Constraints: {'; '.join(constraints)}."
                )
                cases.append(
                    BenchmarkCase(
                        case_id=f"s10_vi_{index:03d}",
                        subset=subset,
                        language="vi",
                        region=region,
                        register=register,
                        genres=(genre,),
                        moods=moods,
                        tempo_bpm=tempo + (index % 3) - 1,
                        duration_seconds=duration,
                        concept=concept,
                        vocal=vocal,
                        structure=structure,
                        code_switch=code_switch,
                        constraints=constraints,
                        direct_prompt_baseline=direct_prompt,
                        source="project_authored_synthetic_s10",
                        license_id="Apache-2.0",
                        permitted_uses=("development", "evaluation", "documentation"),
                        privacy="public_synthetic",
                    )
                )
    return tuple(cases)


def main() -> int:
    cases = build_cases()
    for case in cases:
        case.validate()
    payload: JsonObject = {
        "schema_version": 1,
        "dataset_id": "s10_vietnamese_briefs",
        "version": "1.0.0",
        "title": "Melqivra Vietnamese workflow benchmark v1",
        "provenance": (
            "Project-authored synthetic briefs; no private content, copyrighted lyrics, "
            "living-artist imitation, or model-generated rating data"
        ),
        "license_id": "Apache-2.0",
        "permitted_uses": ["development", "evaluation", "documentation"],
        "created_at": "2026-11-14",
        "cases": [case.to_json() for case in cases],
    }
    payload["checksum"] = benchmark_checksum(payload)
    destination = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "agent_music"
        / "benchmarks"
        / "vietnamese_s10_v1.json"
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(cases)} cases to {destination} ({payload['checksum']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
