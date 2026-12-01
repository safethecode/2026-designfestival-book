PYTHON ?= .venv/bin/python
BOOK := output/pdf/sdf-2026-book.pdf
OFFICIAL_IMAGE_OPTIONS := --work-images-for piglab-2=5 --work-images-for digital-still-life=4 --work-images-for drawingday=4 --work-images-for repairing=4 --work-images-for theleeho=4

.PHONY: book photos crawl refresh check research-queue
book:
	$(PYTHON) scripts/build_book.py

photos:
	$(PYTHON) scripts/crawl.py --images-only $(OFFICIAL_IMAGE_OPTIONS)
	$(PYTHON) scripts/crawl_spots.py --images-only

crawl:
	$(PYTHON) scripts/crawl.py $(OFFICIAL_IMAGE_OPTIONS)
	$(PYTHON) scripts/crawl_spots.py

refresh: crawl
	$(MAKE) book

check:
	$(PYTHON) scripts/check_landscape.py $(BOOK) --require-photos

research-queue:
	$(PYTHON) scripts/discover_work.py
