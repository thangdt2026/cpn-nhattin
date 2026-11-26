import json
from collections import defaultdict
from pathlib import Path
import openpyxl

CANDIDATE_PATHS = [
    Path("data/DVHC_NEW_OLD.xlsx"),
    Path("data/DVHC_NEW_OLD (Anh).xlsx"),
    Path.home() / "Downloads" / "DVHC_NEW_OLD (Anh).xlsx",
    Path.home() / "Downloads" / "DVHC_NEW_OLD.xlsx",
]
OUT_PATH = Path("static/data/dvhc_new.json")


def find_excel_file() -> Path:
    for path in CANDIDATE_PATHS:
        if path.exists():
            return path
    raise FileNotFoundError(
        "Không tìm thấy file Excel DVHC_NEW_OLD.\n"
        "Hãy tải Google Sheet về dạng .xlsx (Tệp -> Tải xuống -> Microsoft Excel) "
        "rồi đặt vào thư mục Downloads hoặc data/DVHC_NEW_OLD.xlsx."
    )


def norm_code(val, width: int) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s.zfill(width) if s.isdigit() else s


def main():
    excel_path = find_excel_file()
    print(f"Đang đọc dữ liệu từ: {excel_path}")

    wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)

    # 1. Đọc Sheet1: gom từ khóa Quận/Huyện & Phường/Xã cũ theo (new_province_code, new_ward_code)
    old_map = defaultdict(set)
    if "Sheet1" in wb.sheetnames:
        ws1 = wb["Sheet1"]
        rows1 = ws1.iter_rows(values_only=True)
        headers1 = [str(h).strip() if h is not None else "" for h in next(rows1)]
        idx1 = {h: i for i, h in enumerate(headers1)}

        for row in rows1:
            p_code = norm_code(row[idx1["new_province_code"]], 2)
            w_code = norm_code(row[idx1["new_ward_code"]], 5)
            old_dist = str(row[idx1["old_district_name"]] or "").strip()
            old_ward = str(row[idx1["old_ward_name"]] or "").strip()
            if p_code and w_code:
                if old_dist:
                    old_map[(p_code, w_code)].add(old_dist.lower())
                if old_ward:
                    old_map[(p_code, w_code)].add(old_ward.lower())

    # 2. Đọc Sheet2: danh mục 2 cấp mới (Tỉnh/TP -> Phường/Xã)
    ws2 = wb["Sheet2"]
    rows2 = ws2.iter_rows(values_only=True)
    headers2 = [str(h).strip() if h is not None else "" for h in next(rows2)]
    idx2 = {h: i for i, h in enumerate(headers2)}

    provinces = {}
    for row in rows2:
        p_name = str(row[idx2["Tỉnh Thành Phố"]] or "").strip()
        if not p_name:
            continue

        raw_city_id = row[idx2["City_id"]]
        city_id = int(float(raw_city_id)) if raw_city_id is not None else None
        p_code = norm_code(row[idx2["Mã TP"]], 2)
        w_name = str(row[idx2["P. Xã"]] or "").strip()
        w_code = norm_code(row[idx2["Mã PX"]], 5)
        note = str(row[idx2["Ghi chú"]] or "").strip()

        if p_code not in provinces:
            provinces[p_code] = {
                "city_id": city_id,
                "code": p_code,
                "name": p_name,
                "wards": [],
            }

        keywords = sorted(old_map.get((p_code, w_code), set()))
        provinces[p_code]["wards"].append({
            "code": w_code,
            "name": w_name,
            "note": note,
            "old_keywords": ", ".join(keywords),
        })

    result = list(provinces.values())
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(result, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    total_wards = sum(len(p["wards"]) for p in result)
    print(f"Hoàn tất! Đã xuất {len(result)} Tỉnh/TP và {total_wards} Phường/Xã -> {OUT_PATH}")


if __name__ == "__main__":
    main()