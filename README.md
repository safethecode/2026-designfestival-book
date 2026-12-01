# 서울디자인페스티벌 2026 기록집

제25회 서울디자인페스티벌 참가사와 작업을 모은 가로 265 × 180 mm 편집본. 참가사와 서울디자인스팟마다 한 페이지를 배정했다. 오른쪽 아래에 설명 칸을 두고, 사진 비율과 장수에 맞춰 작업 사진을 배치했다. 목차 다음 한 페이지에는 참가사 이름을 모았다. 목차에서 섹션 표지를, 참가사 목록과 북마크에서 각 페이지를 바로 열 수 있다.

<a href="downloads/sdf-2026-book.pdf?raw=1"><img src="downloads/download-button.png" width="258" height="48" alt="기록집 PDF 다운로드"></a>

- [공식 참가사 목록](https://seoul.designfestival.co.kr/exhibitor/?_sdf_year=2026)
- [서울디자인스팟 2026 전체 지도](https://p.heypop.kr/curation/ys2enj)

| 분류 | 공식 웹 목록 | 책에 실은 보완 항목 |
| --- | ---: | ---: |
| 디자인브랜드 | 122 | |
| 영 디자이너 프로모션 | 43 | 부스배치도 7 |
| 디자인 스페셜리스트 | 10 | 부스배치도 5 |
| 서울디자인스팟 | 0 | 헤이팝 지도 40 |

디자인브랜드와 디자인 스페셜리스트에 모두 등재된 헤즈는 두 참가 기록을 한 페이지에 담았다.

## 다시 수집하고 책 만들기

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
make photos
make book
make check
```

`make photos`는 저장된 참가사와 스팟 목록의 사진을 받는다. `make refresh`는 공식 웹 목록과 사진을 갱신한 뒤 책을 다시 만든다. `make book`은 로컬에 저장된 자료로 `output/pdf/sdf-2026-book.pdf`를 생성한다. 한글에는 `data/fonts`의 Pretendard를 사용한다. 다른 글꼴 경로를 사용하려면 `scripts/build_book.py --font-dir 경로`로 실행한다.

공식 사이트와 헤이팝에서 다시 받을 수 있는 사진 캐시와 생성한 PDF는 로컬에 저장한다. 별도로 찾아 보강한 사진, 편집 데이터, 글꼴은 저장소에 포함한다.

공식 참가사 자료는 `data/exhibitors.json`, 부스배치도에서 대조한 참가사는 `data/floor-plan-supplement.json`, 장외 공간은 `data/seoul-design-spots.json`에 저장된다. `make research-queue`는 참가사 공식 홈페이지의 작품 및 포트폴리오 후보 링크를 `data/research-queue.json`에 모은다. 작업명과 날짜, 사진, 원출처를 확인한 뒤 프로젝트 데이터에 추가하고 `make book`으로 반영할 수 있다. 작업 사진 보강 자료는 `data/catalog-work-supplement.json`과 `data/floor-projects.json`에 있다.

표지와 섹션은 공식 브랜드 목록의 형광 초록과 사이트 테마의 노랑·핑크·블루·시안에서 색을 가져왔다. 사진은 타일 끝까지 채우고, 한 장만 확인된 작업은 원본과 그 세부를 함께 배치한다. [2026 공식 브랜드 목록](https://seoul.designfestival.co.kr/exhibitor/?_sdf_category=01-design-brand&_sdf_year=2026) · [공식 테마 스타일시트](https://seoul.designfestival.co.kr/wp-content/themes/generatepress_child/style.css)
