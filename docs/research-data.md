# Research data

## Vị trí

Store nghiên cứu (BOTT-10) nằm ngoài repo, không commit, không deploy lên VPS:

- `/Users/louis/Development/bot-trading-data/research/`
  - `mexc-public.sqlite` (18 MB)
  - `exness-public.sqlite` (267 MB)
  - `data-status.md`

Code đọc qua env `RESEARCH_DATA_DIR`. Mặc định: `<repo>/research_data` (đã gitignore).

```bash
export RESEARCH_DATA_DIR=/Users/louis/Development/bot-trading-data/research
```

Module: `backend/app/research_candles.py` (`data_dir()`). Backfill MEXC: `scripts/mexc_public_backfill.py` ghi vào cùng thư mục.

## Backfill lại nếu mất

```bash
RESEARCH_DATA_DIR=... python3 scripts/mexc_public_backfill.py --start 1609459200
python3 scripts/exness_public_backfill.py --db "$RESEARCH_DATA_DIR/exness-public.sqlite" --tf H4 --start 2021-01-01
```

## Kết quả trước BOTT-127

Kết quả backfill, audit coverage và replay cũ cần kiểm tra/chạy lại sau khi sửa BOTT-127; không coi chúng là bằng chứng gate. Không tự chạy lại holdout đã sử dụng hoặc reset epoch: owner phải quyết định quy trình phù hợp với spec bị khóa.

## Workflow thêm plugin chiến thuật mới

1. Viết plugin local.
2. Backtest trên cả 2 store (`mexc-public.sqlite`, `exness-public.sqlite`).
3. Chạy gate `backend/app/research_validation.py`: DSR >= 0.90, PBO <= 0.20, MaxDD <= 20%, mean R > 0 sau phí, >= 100 sự kiện độc lập. Holdout dùng đúng 1 lần.
4. Paper forward: 30 ngày (`early_live_eligible`), 90 ngày (`full_pass`).
5. Owner tự bật Live. Pass gate không tự bật Live. ML/LLM chỉ sinh ứng viên, đi qua cùng gate.
