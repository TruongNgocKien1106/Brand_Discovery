# USE CASES — Brand_Discovery

**Mục tiêu/UC đã được người dùng duyệt trong hội thoại;** bảng TestId dưới đây đăng ký lát cắt code đầu tiên. Các tích hợp chưa có vẫn là `NOT_VERIFIED`, không tự tuyên bố PASS toàn bộ UC.

### UC-001 — Tiếp nhận URL và manh mối logo

Tác nhân: người sử dụng nhập URL một trang web công khai. Hệ thống giữ dữ liệu tham chiếu chỉ đọc; khi có logo URL trong HTML chỉ ghi nhận là manh mối, không tự xác minh. Thiếu logo không chặn xử lý. Tương lai hỗ trợ HTML, screenshot, bbox và crop.

#### UC-001-S01 — URL hợp lệ nhưng không có logo

- **Input:** URL HTTPS, HTML không chứa logo.
- **Expected:** vẫn tạo JSON, `logo_url_hints=[]`, không tự đưa vào staging.
- **TestId:** `TC-UC-001-S01-001` — Required Unit.

#### UC-001-S02 — URL logo chỉ là manh mối

- **Input:** metadata `og:image` và logo `<img>`.
- **Expected:** giữ URL liên quan, `logo_verified=false`, không tự tải/sửa ảnh gốc.
- **TestId:** `TC-UC-001-S02-001` — Required Unit.

#### UC-001-S03 — URL đầu vào không an toàn

- **Input:** HTTP, IP literal, URL có credential, cổng lạ, scheme file.
- **Expected:** từ chối trước khi gửi request.
- **TestId:** `TC-UC-001-S03-001` — Required Unit.

#### UC-001-S04 — Thử nghiệm nhiều URL qua `link.txt`

- **Input:** tệp UTF-8 `link.txt` có 1–10 URL HTTPS công khai; lệnh CLI `--links link.txt` dùng cho smoke test, không thay đổi chức năng input một URL của sản phẩm.
- **Expected:** kiểm tra toàn bộ URL trước khi gửi request, loại trùng; chạy tuần tự và ghi JSON từng URL trong `output/`. URL lỗi phải giữ trạng thái `NOT_VERIFIED` mà không làm mất kết quả URL khác; không sửa BKB.
- **TestId:** `TC-UC-001-S04-001` — Required Unit, parse/deduplicate/bounds.
- **TestId:** `TC-UC-001-S04-002` — Required Unit, bảo vệ đường dẫn/tệp thử nghiệm.
- **TestId:** `TC-UC-001-S04-003` — Required Integration, hai nhánh BKB trên cùng batch.
- **TestId:** `TC-UC-001-S04-004` — Required Unit, lỗi một URL không che các kết quả khác.
- **TestId:** `TC-UC-001-S04-005` — Required Integration, CLI ghi kết quả vào `output/`.
- **TestId:** `TC-UC-001-S04-006` — Required Unit, báo riêng tín hiệu BKB, BIR và xác minh trong log của mỗi case.
- **TestId:** `TC-UC-001-S04-007` — Required Unit, case lỗi vẫn có log, không làm mất case thành công và không cho phép chèn dòng log giả.
- **TestId:** `TC-UC-001-S04-008` — Required Integration, CLI ghi từng dòng `[LIVE_CASE]`, `[LIVE_SUMMARY]` và JSON partial truthfully.
- **TestId:** `TC-UC-001-S04-009` — Required Unit, chỉ cho phép log case khi có `--links` và đường dẫn JSON.
- **Runtime nghiệm thu bổ sung:** `run.ps1 -Profile LiveURLs` thực thi lại toàn bộ Required tests rồi mới chạy URL công khai với checkpoint BIR thật; log chuẩn `D:\AI_Logs\Brand_Discovery.log` ghi từng case và báo thất bại nếu có URL không xác minh được. Kiểm chứng Windows cho patch hiện tại: **NOT_VERIFIED**. Dự đoán CatBoost thuộc nghiên cứu, không xác minh quyền sở hữu website.

### UC-002 — Unified Recognition đa mô hình

BIR Review (3) và Logo Model chạy song song khi khả dụng; không cộng trực tiếp confidence; giữ bất đồng `AMBIGUOUS`, được Verification-only khi có nguồn độc lập. BIR inference parity và Logo Model thật **chưa xác minh** (trọng số không nằm trong context). Adapter ONNX cục bộ chỉ chạy khi được người dùng cấu hình và manifest đúng SHA-256, preprocessing, nhãn Brand ID, calibration. Không tự tải trọng số hoặc tin nhãn website; kết quả model không làm thay đổi BKB hoặc xác nhận quyền sở hữu website. Khi cả hai khả dụng, chạy song song; model đồng ý chỉ là `MATCHED` ở tầng dự đoán, bất đồng `AMBIGUOUS`; thiếu ảnh/thông tin thì `UNKNOWN`, thiếu model/runtime thì `UNAVAILABLE`.

#### UC-002-S01 — Không có model được cấu hình

- **Expected đã duyệt:** `recognition.UNAVAILABLE`, không tải thêm ảnh và không thay đổi BKB.
- **TestId:** `TC-UC-002-S01-001` — Required Unit.

#### UC-002-S02 — Model đồng thuận vào Brand ID BKB

- **Expected:** `recognition.MATCHED` ở tầng model với bằng chứng model; `identity_verified=false`, `precheck=POSSIBLE_EXISTING`, không làm giàu/staging.
- **TestId:** `TC-UC-002-S02-001` — Required Unit (đầu ra model mô phỏng, không phải checkpoint thật).

#### UC-002-S03 — Bất đồng hoặc một model không chạy

- **Expected đã duyệt:** hai ID khác nhau → `AMBIGUOUS` không cộng điểm; một model lỗi → không giả đồng thuận, giữ `UNKNOWN` và ghi lỗi.
- **TestId:** `TC-UC-002-S03-001`, `TC-UC-002-S03-002` — Required Unit.

#### UC-002-S04 — Thu thập ảnh giới hạn

- **Expected:** logo đầu thất bại thì dùng manh mối ảnh tiếp theo trong hạn mức; không có ảnh thì `UNKNOWN`.
- **TestId:** `TC-UC-002-S04-001`, `TC-UC-002-S04-002` — Required Unit.

#### UC-002-S05 — Model provenance và bảo vệ mạng

- **Expected:** sai SHA-256/nhãn BKB/cấu hình, thiếu model rõ ràng → fail closed; không theo URL ảnh đến địa chỉ IP hoặc redirect host không được phép; không xử lý SVG/HTML như ảnh model.
- **TestId:** `TC-UC-002-S05-001`, `TC-UC-002-S05-002`, `TC-UC-002-S05-003`, `TC-UC-002-S05-004` — Required Unit.
- **Actual ONNX checkpoint/Windows:** NOT_VERIFIED; test dùng model double chỉ xác minh điều phối, không tuyên bố parity BIR/Logo.

#### UC-002-S06 — Screenshot HTML cô lập, OCR và DINOv2 local (nghiên cứu)

- **Expected:** `--bir-visual` chỉ có hiệu lực khi cấu hình BIR Review (3).
  Render HTML đã được fetch qua browser offline (không JavaScript, không tải
  resource phụ), ảnh raster dưới 2 MiB, OCR từ ảnh thật khi Tesseract có sẵn.
  DINOv2 chỉ nạp trọng số local đúng revision/hash, không tải tự động.
- **Expected:** Từng case báo riêng `BIRScreenshot`, `BIROCR`, `BIRDino`, lỗi
  render/OCR và SHA-256 ảnh; nếu thiếu runtime thì ghi rõ `UNAVAILABLE`, có
  thể fallback logo-only research, nhưng tuyệt đối không nâng thành xác minh,
  staging hoặc sửa BKB. Screenshot cô lập không bảo đảm parity với live-page.
- **TestId:** `TC-UC-002-S06-001` — Required Unit, screenshot và OCR có nguồn.
- **TestId:** `TC-UC-002-S06-002` — Required Unit, giới hạn ảnh/HTML và lỗi OCR.
- **TestId:** `TC-UC-002-S06-003` — Required Integration, không tự xác nhận BKB.
- **TestId:** `TC-UC-002-S06-004` — Required Unit, screenshot khi thiếu logo.
- **TestId:** `TC-UC-002-S06-005` — Required Unit, CLI chặn visual thiếu BIR.
- **TestId:** `TC-UC-002-S06-006` — Advisory Integration, checkpoint CatBoost
  thật nhận screenshot/OCR, vẫn ở `research_only` (SKIP nếu thiếu runtime).
- **TestId:** `TC-UC-002-S06-007` — Required Unit, browser không điều hướng
  URL và chặn request phụ, JavaScript và Service Worker.
- **TestId:** `TC-UC-002-S06-008` — Advisory Integration, đường CombinedIndex
  DINO với encoder double, không giả nhận diện chính thức hay parity encoder.

#### UC-002-S07 — DINOv2 Embedding Retrieval và cache kết quả nghiên cứu

- **Expected:** Dùng vector tham chiếu DINOv2 nguyên gốc, revision cố định và
  chuẩn hóa cosine để truy hồi tối đa Top-50, không thay đổi schema CatBoost.
  Chỉ khi người vận hành chủ động tải checkpoint DINOv2 vào `models/` mới bật
  nhánh neural; không truy cập model hub trong CLI bình thường/Required.
- **Expected:** Cache vector 384 chiều theo hash ảnh + model/preprocess trong
  `output/` để tối ưu các lần chạy có pixel trùng, có cache hit/miss và Top-K
  trong log/JSON. Không dùng cache như dữ liệu BKB hoặc tín hiệu xác minh; model
  vẫn `research_only`, BKB chỉ đọc, staging=false.
- **TestId:** `TC-UC-002-S07-001` — Required Unit, cache hit và cache miss.
- **TestId:** `TC-UC-002-S07-002` — Required Unit, đổi model và cache hỏng.
- **TestId:** `TC-UC-002-S07-003` — Required Unit, chặn redirect output/cache.
- **TestId:** `TC-UC-002-S07-004` — Required Unit, provisioning ghim revision.
- **TestId:** `TC-UC-002-S07-005` — Required Unit, chỉ tải model theo lệnh rõ ràng.
- **TestId:** `TC-UC-002-S07-006` — Required Integration, Top-K từ BIR index
  thật với encoder double, không nâng xác minh hoặc sửa BKB.
- **TestId:** `TC-UC-002-S07-007` — Required Integration, CatBoost builder
  thật dùng cache trên hai lượt ảnh giống nhau (encoder double).
- **TestId:** `TC-UC-002-S07-008` — Required Unit, đủ website FETCHED vẫn
  chưa được PASS neural khi một case DINO lỗi hoặc chưa chạy.
- **Runtime nghiệm thu:** Trọng số DINOv2 cục bộ thực + 4 URL ngoài Windows
  và ít nhất một lần lặp lại; kiểm chứng Top-K, cache hit/miss, thời gian và
  tác động nhận diện. **NOT_VERIFIED** trước khi có log thật.

#### UC-002-S08 — Timing and embedding quality diagnostics (research only)

- **Input:** the existing real `LiveURLs` workflow, with offline Required
  suite and four public URLs. The previous 334.711-second Windows run is
  historical evidence, not an expected speed target or a performance PASS.
- **Expected:** individual elapsed wall times for HTML fetch, parsing, BKB,
  screenshot, OCR, model feature build, encoder, combined DINO query, CatBoost,
  and per-URL total; separately expose Python model initialization and all
  cases wall time. Missing stages are marked unavailable, not zero-work PASS.
- **Expected:** report a stable stage-specific Chromium error without leaking
  page content; retry only a transient browser startup once under the same
  no-network isolation rules. Exact cross-brand duplicate DINO reference rows
  and Top-K near-unit plateaus are flagged as *advisory*, not deleted or used
  for acceptance, while BKB/model data remain unchanged.
- **TestId:** `TC-UC-002-S08-001` — Required Unit, timing and immutable BKB.
- **TestId:** `TC-UC-002-S08-002` — Required Unit, bounded browser error code.
- **TestId:** `TC-UC-002-S08-003` — Required Unit, transient startup retry cap.
- **TestId:** `TC-UC-002-S08-004` — Required Integration, authentic frozen reference collisions.
- **TestId:** `TC-UC-002-S08-005` — Required Unit, cosine plateau only advisory.
- **TestId:** `TC-UC-002-S08-006` — Required Unit, terminal timing and identity separation.
- **Windows runtime:** Required + live URL results, timing stability and any
  speedup must be separately verified. Never mutate BKB or promote BIR research.

#### UC-002-S09 — Đánh giá BIR trên dữ liệu có nhãn, tránh data leakage (research only)

- **Input đã duyệt:** `Input_BIR/brand_labeled/labels.csv` và gói `BIR_Training_Review (3).zip` gốc. Thay danh sách URL ngẫu nhiên mặc định bằng tập có nhãn.
- **Expected:** Dashboard `Đánh giá BIR` đọc dự đoán outer-test đã lưu của 5 outer folds / 3 inner folds, kiểm tra SHA-256 của label index và ba artifact; nối sample ID, cohort và group–outer fold. Mỗi mẫu được nhận đúng một outer fold, mỗi group thuộc đúng một fold. Không dùng checkpoint refit cuối để tạo kết quả test trên fold cũ.
- Hiện đủ 1.964 mẫu: 1.613 có dự đoán, 351 bị loại. Không tính 25 mẫu Có BKB thiếu ánh xạ ID là đúng danh tính. Lọc Đúng / Sai / Không rõ; accuracy Có/Không riêng với accuracy đúng ID hoặc từ chối đúng, Top 1/5 trên mẫu có ID, precision/recall/F1 Có BKB, coverage và ma trận nhầm lẫn. Mơ hồ/lỗi không tính đúng; hiện phạm vi và mẫu số.
- Hiện Top 5 và nguồn hỗ trợ thật của ứng viên hạng 1; không suy ra SHAP từ điểm tổng, không dùng checkpoint cuối để tạo SHAP cho outer-test. Nhận diện thực tế vẫn sinh SHAP cùng suy luận. Screenshot cục bộ được giới hạn kích thước, kiểm tra tiền tố SHA-256 và chỉ cấp trong phiên hợp lệ. Dữ liệu đánh giá chỉ đọc, không vào hàng chờ duyệt, không crawl/sửa BKB. Dữ liệu lịch sử là CV trên tập phát triển, không phải blind test hay lần chạy mới checkpoint cuối.
- **TestId:** `TC-UC-002-S09-001` — Required Integration: archive ghim hash, coverage, group/fold và chỉ số/mẫu số thực.
- **TestId:** `TC-UC-002-S09-002` — Required Unit: label index hoặc archive sai không được báo kết quả.
- **TestId:** `TC-UC-002-S09-003` — Required HTTP: tab mặc định, lọc đủ ba nhóm, mẫu bị loại, xác thực phiên, không gọi model hoặc sửa input.
- **TestId:** `TC-UC-002-S09-004` — Required Unit: screenshot khớp hash, chặn đường dẫn ngoài tập và ảnh thay đổi.
- **Bổ sung đã duyệt:** `ReviewEvaluation` tái chạy 5 outer/3 inner fold trên dữ liệu cục bộ theo split gốc, sử dụng BKB và encoder đã xác minh. Chọn tham số/fit chỉ trên outer-train; lưu prediction, Top 5, giải thích Ranking và Decision của đúng model outer fold, ngưỡng và provenance. Không thay checkpoint triển khai hoặc gọi mạng. Dữ liệu có thể khác lịch sử do dùng tham chiếu float16 đã lưu; không báo kết quả lịch sử là kết quả mới. Bốn nhóm URL, HTML, OCR (gộp ảnh), Truy hồi & đối chiếu hiển thị tỷ trọng và dấu đóng góp thật; không suy diễn từ điểm cuối. Không có ứng viên thì báo rõ.
- **TestId:** `TC-UC-002-S09-005` — Required Integration: model CatBoost/Logistic thật, đóng góp cộng tính đúng điểm thô và calibration; kiểm tra hai gate độc lập.
- **TestId:** `TC-UC-002-S09-006` — Required Unit: từ chối split sai, group leakage và thiếu coverage ở outer/inner fold.
- **TestId:** `TC-UC-002-S09-007` — Required Unit: báo cáo khớp mẫu, điểm, quyết định; biểu đồ Ranking/Decision dùng đúng dữ liệu; từ chối thiếu/sai giải thích.
- **TestId:** `TC-UC-002-S09-008` — Required Integration: thiếu media dừng trước fit; báo cáo lỗi không giả làm kết quả mới; không sửa input.
- **TestId:** `TC-UC-002-S09-009` — Required Integration: tái tạo đúng membership outer-test và audit inner fold của split ghim khi thư viện đổi cách shuffle; sai hash corpus, group hoặc audit vẫn dừng trước fit.
- **Windows nghiệm thu:** `ReviewEvaluation` chạy đủ outer-test và mở dashboard nếu thành công. `ReviewUI` chỉ đọc kết quả đã lưu, không train/crawl. Kiểm tra chỉ số, ma trận, ba nhóm, Ranking/Decision, Top 5 và screenshot; `Nhận diện thực tế` vẫn chạy riêng. Full replay và holdout độc lập của checkpoint hiện tại chưa xác minh.

#### UC-002-S10 — BIR Text-only Ranking và đánh giá đối chiếu

- **Expected:** giữ nguyên gói BIR gốc, gói Text-only cũ nếu có, corpus/BKB và kết quả lịch sử. `ReviewEvaluation` huấn luyện CatBoost Ranker riêng từ URL/HTML/OCR text và tín hiệu tổng hợp; không DINOv2, logo similarity, Decision, Open-set thresholds hoặc fit inner folds. Kiểm tra OCR trên mẫu thật trước khi fit; tái sử dụng cache OCR theo nội dung và phiên bản. Cùng split 1.613 mẫu, giữ 351 loại. Mỗi outer fold fit một ranker trên mẫu Có BKB ánh xạ ID thuộc outer-train; outer-test score và SHAP hạng nhất; không dùng final checkpoint làm test. Recipe cố định. Top 1/5/MRR@5 trên 1.000 mẫu có ID; 588 ngoài BKB và 25 thiếu ID không chấm ranking. Dashboard so baseline lịch sử, báo mẫu số, điểm có dấu/tỷ trọng, Top 5; không gọi model khi đọc báo cáo. Chỉ publish gói mới sau khi đủ kết quả hợp lệ. Điểm ranking không phải xác suất hoặc quyết định Có/Không có BKB. Nhận diện mới vẫn giữ ranh giới nghiệp vụ và quyền research-only.
- **TestId:** `TC-UC-002-S10-001` — Required Integration: truy xuất BKB thật bằng text, schema không có đặc trưng ảnh, không khởi tạo encoder.
- **TestId:** `TC-UC-002-S10-002` — Required Integration: fit CatBoost Ranker thật một lần trên outer-train, không fit classifier, group disjoint, SHAP ranking khớp điểm; từ chối leakage.
- **TestId:** `TC-UC-002-S10-003` — Required Unit: báo cáo Ranking so baseline, mẫu số/MRR@5 và không chấm mẫu ngoài BKB; UI Top 5 và SHAP, từ chối trường Decision/đặc trưng ảnh.
- **TestId:** `TC-UC-002-S10-004` — Required Unit: OCR cache đúng nội dung và phiên bản, không cache lỗi.
- **TestId:** `TC-UC-002-S10-005` — Required Unit: Nhận diện thực tế và Đánh giá BIR dùng cùng tỷ trọng SHAP ròng có dấu (%) của ứng viên Top 1, không hiện cột SHAP gốc ở biểu đồ chính; chi tiết giữ SHAP gốc và tỷ trọng từng đặc trưng trong nhóm. Nhóm `combined` hiển thị là Truy hồi & đối chiếu trên biểu đồ và hộp thoại; giữ nguyên dữ liệu đã lưu. Tổng độ lớn tỷ trọng bằng 100% nếu có đóng góp; tổng bằng 0 không tạo tỷ lệ giả. Xử lý đóng góp triệt tiêu, giữ nguyên điểm và Top 5; cả hai tab Text-only hiển thị tỷ trọng Softmax (%) trên tối đa 5 ứng viên thực có, giữ nguyên thứ tự và điểm Ranking gốc trong hộp thoại. Tổng trước làm tròn bằng 100% nếu đủ điểm hữu hạn, thiếu điểm hoặc không hợp lệ thì không tạo tỷ lệ giả. Đây không phải xác suất. BIR gốc giữ cách hiển thị điểm lịch sử. Rank 1 không tự xác nhận BKB, dữ liệu không đủ không biến thành ứng viên mới.
- **TestId:** `TC-UC-002-S10-006` — Required Unit: chỉ ba KPI chính, baseline và phạm vi trong màn con; bấm nhóm SHAP mở bảng gọn đặc trưng và đóng góp có dấu đã lưu, cột đầu vào chỉ hiện khi có dữ liệu, không lặp diễn giải; không fit/inference khi mở; đầu vào hoặc trích đoạn thiếu không được tạo giả, dữ liệu văn bản được escape. Nhận diện mới lưu vector hạng 1 và trích đoạn khớp tên giới hạn.
- **Windows nghiệm thu:** chạy `ReviewEvaluation` đủ 1.613 outer-test với 5 outer fits và final fit, không Decision; kiểm tra báo cáo và model ở `models/bir_text_ranker`, model gốc không đổi, nhận diện URL mới có SHAP; `ReviewUI` không fit/crawl. So sánh cùng cohort không phải blind test hoặc ablation kiểm soát một biến.

### UC-003 — BKB Pre-check đa tín hiệu

Nhận diện `EXISTING`, `POSSIBLE_EXISTING`, `NOT_FOUND`. Lát cắt đầu còn ghi `precheck_before_fetch` (đối chiếu hostname ngay trước mạng), sau đó mới bổ sung bằng chứng HTML khi cần. Trước khi có verified official-domain mapping, tên từ website chỉ tạo `POSSIBLE_EXISTING`; không tự hợp nhất danh tính gần giống hoặc tạo brand mới. Snapshot đã kích hoạt được tích hợp sau, chỉ cho cập nhật an toàn.

#### UC-003-S01 — Tên trùng BKB

- **Expected:** chỉ `POSSIBLE_EXISTING` và có Brand ID, không tự xác nhận `EXISTING`.
- **TestId:** `TC-UC-003-S01-001` — Required Unit.

#### UC-003-S02 — Hostname nhái tên thương hiệu

- **Expected:** không tạo quyết định chắc chắn, không đưa staging.
- **TestId:** `TC-UC-003-S02-001` — Required Unit.

#### UC-003-S03 — Brand ID khác nhau

- **Expected:** không tự gộp Sony với Sony Store.
- **TestId:** `TC-UC-003-S03-001` — Required Unit.

#### UC-003-S04 — BKB chỉ đọc

- **Expected:** bytes của CSV BKB không thay đổi sau tra cứu.
- **TestId:** `TC-UC-003-S04-001` — Required Unit.

#### UC-003-S05 — Không được xuất kết quả vào dữ liệu gốc

- **Expected:** chỉ ghi report bên trong `output/` của dự án, chặn đường dẫn đích `Input_BIR` hoặc ngoài project.
- **TestId:** `TC-UC-003-S05-001` — Required Unit.
- **TestId:** `TC-UC-003-S05-002` — Required Unit, từ chối output root bị chuyển hướng sang dữ liệu gốc.

### UC-004 — Discovery và xác minh độc lập

Nguồn đích: Wikidata + Search API + targeted crawl. Bước hiện tại chỉ lấy tối đa một HTML page và robots, kiểm tra an toàn, lưu hồ sơ ứng viên khi `NOT_FOUND` với nguồn của từng trường nhưng evidence **chưa đủ độc lập**. `NOT_FOUND` không phải thương hiệu mới; chưa thể `READY_FOR_STAGING`.

#### UC-004-S01 — Trang chưa trùng BKB

- **Expected:** có metadata/timestamp/SHA-256 và `INSUFFICIENT_EVIDENCE`, không auto staging.
- **TestId:** `TC-UC-004-S01-001` — Required Unit.
- **TestId:** `TC-UC-004-S01-002` — Required Unit, metadata/JSON-LD và nguồn của từng trường trong hồ sơ ứng viên.
- **TestId:** `TC-UC-004-S01-003` — Required Unit, JSON-LD không được làm bằng chứng xác minh độc lập hoặc kích hoạt tải URL khác.
- **TestId:** `TC-UC-004-S01-004` — Required Unit, JSON-LD sai hoặc quá lớn không làm hỏng toàn bộ kết quả.
- **TestId:** `TC-UC-004-S01-005` — Required Unit, tải trang HTML lớn hơn 512 KiB trong giới hạn mới 2 MiB, không thay đổi giới hạn robots/image.
- **TestId:** `TC-UC-004-S01-006` — Required Unit, từ chối HTML vượt 2 MiB theo Content-Length hoặc theo số byte thực đọc.

#### UC-004-S02 — DNS đến mạng nội bộ

- **Expected:** chặn trước kết nối.
- **TestId:** `TC-UC-004-S02-001` — Required Unit.

#### UC-004-S03 — Robots disallow

- **Expected:** không tải trang bị cấm.
- **TestId:** `TC-UC-004-S03-001` — Required Unit.

#### UC-004-S04 — Chuyển hướng www hợp lệ

- **Expected:** sau redirect HTTPS đến `www.` tương đương, kiểm tra robots ở cả địa chỉ mới trước khi tải nội dung. Nếu Location quảng bá HTTP, chỉ thử đích HTTPS tương ứng qua cùng kiểm tra an toàn và giới hạn redirect; không gửi request HTTP.
- **TestId:** `TC-UC-004-S04-001` — Required Unit.
- **Bổ sung đã duyệt (25/11/2026):** robots.txt được theo tối đa 5 chuyển hướng HTTPS trong cặp host/www tương đương (Location HTTP chỉ được thử lại bằng HTTPS); áp dụng quy tắc theo host ban đầu, không bỏ qua Disallow; thiếu Location, lặp, quá giới hạn, đích không an toàn hoặc host ngoài phạm vi đều chặn.
- **TestId:** `TC-UC-004-S04-002` — Required Unit: robots 301 tới www, kiểm tra lại khi trang chuyển hướng, Disallow và chặn đích ngoài phạm vi/lặp/quá giới hạn/thiếu Location.

#### UC-004-S05 — Chuyển hướng sang host khác

- **Expected:** từ chối trước request đến host mới không tương đương.
- **TestId:** `TC-UC-004-S05-001` — Required Unit.

#### UC-004-S06 — Tra cứu mạng khi BIR thật trả UNKNOWN

- **Expected:** BIR nghiên cứu `UNKNOWN` (hoặc thiếu ảnh không thể chạy BIR)
  tự động tìm kiếm bằng Wikidata; Brave chỉ được dùng khi người vận hành chủ
  động cung cấp API key. `MATCHED` nghiên cứu không bị kích hoạt tìm kiếm
  chỉ vì product status luôn là `UNKNOWN`.
- **Expected:** giới hạn truy vấn/response và tên miền API; không mở website
  trong kết quả tìm kiếm, không đưa dữ liệu tìm được vào BKB, không xác nhận
  website sở hữu domain chỉ vì Wikidata có property `P856`.
- **Expected:** mỗi URL xuất bằng chứng và lỗi provider riêng; search lỗi
  không được coi là PASS chỉ dựa vào `FETCH_COMPLETE`; offline tests không
  thực hiện mạng hoặc dùng API key thật.
- **TestId:** `TC-UC-004-S06-001` — Required Integration, UNKNOWN tìm Wikidata, bằng chứng có nguồn, BKB read-only.
- **TestId:** `TC-UC-004-S06-002` — Required Unit, nghiên cứu MATCHED không gọi Search API.
- **TestId:** `TC-UC-004-S06-003` — Required Unit, thiếu ảnh BIR có fallback tìm kiếm.
- **TestId:** `TC-UC-004-S06-004` — Required Unit, Brave opt-in, dữ liệu kết quả không tạo request hay làm lộ key.
- **TestId:** `TC-UC-004-S06-005` — Required Integration, API lỗi giữ NOT_VERIFIED và log riêng.
- **TestId:** `TC-UC-004-S06-006` — Required Unit, cố định endpoint và chặn response không đúng JSON/redirect.
- **TestId:** `TC-UC-004-S06-007` — Required Unit, kết quả rỗng không chứng minh brand mới.
- **TestId:** `TC-UC-004-S06-008` — Required Integration, CLI tự gọi Search sau UNKNOWN và FAIL live gate khi API lỗi.
- **TestId:** `TC-UC-004-S06-009` — Required Unit, BIR ONNX UNKNOWN kích hoạt Search, Logo Model UNKNOWN không kích hoạt.
- **TestId:** `TC-UC-004-S06-010` — Required Integration, QID + tên + P856 trùng chỉ sinh POSSIBLE_EXISTING, không tạo verified identity.
- **TestId:** `TC-UC-004-S06-011` — Required Unit, fetch property-scoped P856 only; no full-claim response.
- **TestId:** `TC-UC-004-S06-012` — Required Unit, a Brave Top-1 spoofed host cannot prove official domain.
- **TestId:** `TC-UC-004-S06-013` — Required Unit, skip paid Brave fallback when Wikidata P856 hostname is already a candidate.
- **TestId:** `TC-UC-004-S06-014` — Required Integration, partial Wikidata details failure remains PARTIAL and fails LiveURLs search gate.
- **TestId:** `TC-UC-004-S06-015` — Required Unit, bound property requests to six QIDs per case.
- **TestId:** `TC-UC-004-S06-016` — Required Unit, empty Wikidata and lookalike domains never imply verified identity.
- **TestId:** `TC-UC-004-S06-017` — Required Unit, HTTP 429 Retry-After được tôn trọng với một lần retry có giới hạn.
- **TestId:** `TC-UC-004-S06-018` — Required Unit, Retry-After dài chặn truy vấn tiếp và không tạo request storm.
- **TestId:** `TC-UC-004-S06-019` — Required Integration, cache P856 theo QID giảm request lặp, BKB không đổi.
- **TestId:** `TC-UC-004-S06-020` — Required Unit, cache P856 hết hạn/hỏng bị truy vấn lại.
- **TestId:** `TC-UC-004-S06-021` — Required Integration, lỗi 429 vẫn PARTIAL và ghi thời gian Retry-After an toàn.
- **TestId:** `TC-UC-004-S06-022` — Required Unit, cache QID hợp lệ còn được dùng khi API đang bị giới hạn.

### UC-005 — Handoff sang Auto BKB Update

Khi đủ xác minh độc lập, gói JSON + logo được phép lưu + bằng chứng + SHA-256, giữ `candidate_id` và revision, gửi đến mock receiver độc lập. Bản đầu chưa xác minh độc lập nên **không xuất `READY_FOR_STAGING`**. Mock receiver và updater thật chưa tích hợp; không sửa BKB.

#### UC-005-S01 — Operator-reviewed pending brands (2026-11-20)

- **Input:** URL inspection yields `NOT_FOUND` and an unverified discovery profile.
- **Expected:** append/deduplicate a `PENDING_REVIEW` entry under `output/` with
  stable ID and source checksums; do not add `POSSIBLE_EXISTING`/failed-fetch
  sites to the new-brand queue. Queue evidence is not verification.
- **Expected:** only an explicit standalone local CLI command can mark an
  entry `APPROVED_FOR_FURTHER_VERIFICATION` or `REJECTED_BY_OPERATOR`;
  subsequent crawls cannot reset the operator decision. No authentication is
  implied by local CLI review. Both transitions keep `identity_verified=false`,
  `ready_for_staging=false`, and make no Auto BKB Update call or BKB edit.
- **TestId:** `TC-UC-005-S01-001` — Required Integration, unmatched-only queue and immutable BKB.
- **TestId:** `TC-UC-005-S01-002` — Required Unit, stable de-duplication and decision preservation.
- **TestId:** `TC-UC-005-S01-003` — Required Unit, manual reject/approve never publishes.
- **TestId:** `TC-UC-005-S01-004` — Required Unit, corrupt/redirected output denied.
- **TestId:** `TC-UC-005-S01-005` — Required Integration, standalone offline review CLI.
- **TestId:** `TC-UC-005-S01-006` — Required Unit, truthful terminal review ID.
- **Runtime on Windows:** NOT_VERIFIED until the patched `LiveURLs` and review
  output are inspected. The external Auto BKB Update receiver is out of scope.

## Nghiệm thu MVP đầy đủ (chưa thực hiện)

Precision ≥98% trên candidate được tự chấp nhận, Brand Recall ≥70% theo **thương hiệu mới duy nhất**, Website Recall báo riêng; độc lập với dataset BIR, báo 95% CI. Bộ nghiệm thu phương án A: tối thiểu 100 brand mới, 100 candidate tự chấp nhận, 50 trường hợp đối chứng, do người xác minh nhãn chuẩn. Kết quả offline UnitTests của lát cắt đầu **không thay thế** phép đo này.

#### UC-004-S07 — Phân biệt QID cùng domain và quan hệ BKB chỉ đọc

- **Expected:** Khi Wikidata trả nhiều QID có cùng hostname, bộ phân giải giữ
  riêng `EXACT_PATH`, `SITE_ROOT`, `CLAIMED_SECTION`,
  `HOST_ONLY_OTHER_PATH`; giấy phép/trang con không được gộp với tổ chức vì
  cùng `P856` domain. Gợi ý loại thực thể từ mô tả được ghi rõ là heuristic,
  không giả định đã kiểm chứng `P31`.
- **Expected:** Ứng viên thực thể chính chỉ là `PRIMARY_CANDIDATE_UNVERIFIED`,
  hoặc `AMBIGUOUS` nếu có nhiều ứng viên ngang nhau. Quan hệ từ
  `Input_BIR/BKB/brands.csv` chỉ là manh mối, không tự nhập/gộp/thay đổi
  Brand ID; `POSSIBLE_EXISTING` vẫn yêu cầu QID trong BKB, tên BKB khớp và
  P856 phù hợp đường dẫn. Mọi kết quả phải giữ `identity_verified=false`,
  `ready_for_staging=false`.
- **Expected:** Không thêm Wikidata request mới; Brave fallback được phép nếu
  chỉ có P856 trỏ tài liệu con. Terminal/JSON ghi ứng viên chính và đường dẫn
  để đối chiếu từng case, không tự gọi đó là website chính chủ.
- **TestId:** `TC-UC-004-S07-001` — Required Integration, Mozilla/Corporation/License giữ QID tách biệt và BKB bất biến.
- **TestId:** `TC-UC-004-S07-002` — Required Unit, Python language khác website entity.
- **TestId:** `TC-UC-004-S07-003` — Required Unit, phân biệt đường dẫn và host giả mạo.
- **TestId:** `TC-UC-004-S07-004` — Required Unit, hai QID cùng tên/domain chưa đủ tự chọn.
- **TestId:** `TC-UC-004-S07-005` — Required Unit, quan hệ BKB chỉ là manh mối.
- **TestId:** `TC-UC-004-S07-006` — Required Unit, terminal phân biệt Primary QID và P856 QID đầu tiên.
- **TestId:** `TC-UC-004-S07-007` — Required Unit, P856 cùng host nhưng trỏ tài liệu con không ngăn Brave fallback.

### Manual review browser interface (UC-005 presentation path)

The local UI is entered explicitly through `--review-ui`, on loopback only.
`TC-UC-005-S01-007`: pending candidates and evidence appear in an escaped
browser view, with a meaningful empty-list state. `TC-UC-005-S01-008`:
explicit form decisions require a note/session token and change only the
existing review queue; neither action can mark identity verified, enable
staging or update BKB. `TC-UC-005-S01-009`: unauthenticated/CSRF requests,
malicious candidate text, and corrupted queue data fail closed.

### UC-005-S02 — Xem trước và xuất yêu cầu BKB thủ công (chưa Publish)

- **Input:** Hồ sơ review chưa xác minh, đã được duyệt *để xác minh tiếp*.
- **Expected:** Người vận hành được sửa thông tin đề xuất, chọn thêm mới hoặc
  liên kết Brand ID có thật, nhìn thấy cảnh báo trùng lặp và preview; không tạo
  request nếu hồ sơ chưa duyệt/từ chối hoặc thiếu xác nhận an toàn.
- **Expected:** Gói `output/bkb_change_requests/*.json` chỉ xuất sau thao tác
  xác nhận riêng; mã preview và checksum BKB được so khớp lại ở backend.
  Xuất lại giống hệt phải idempotent; không ghi đè bản khác; QID đã có sẵn
  không được đề xuất thêm mới; snapshot thay đổi phải chặn. Không bao giờ
  cấp ID, xác minh domain, staging, gọi updater hoặc ghi BKB/model.
- **TestId:** `TC-UC-005-S02-001` — Required Unit, chặn pending/rejected.
- **TestId:** `TC-UC-005-S02-002` — Required Unit, xuất bản nháp idempotent, BKB bất biến.
- **TestId:** `TC-UC-005-S02-003` — Required Unit, liên kết Brand ID tồn tại.
- **TestId:** `TC-UC-005-S02-004` — Required Unit, chặn QID trùng và snapshot cũ.
- **TestId:** `TC-UC-005-S02-005` — Required Unit, preview sai/hash cũ và ghi đè bị từ chối.
- **TestId:** `TC-UC-005-S02-006` — Required Unit, chặn đường dẫn output chuyển hướng.
- **TestId:** `TC-UC-005-S02-007` — Required Unit, URL/loại thực thể/ack hợp lệ.
- **TestId:** `TC-UC-005-S02-008` — Required Integration, duyệt → preview → xuất từ web cục bộ.
- **TestId:** `TC-UC-005-S02-009` — Required Integration, chặn HTTP/CSRF/xuất khi chưa duyệt.
- **Windows nghiệm thu:** người dùng mở UI, duyệt hồ sơ, xuất file nháp và
  kiểm tra BKB không đổi. Không được coi đó là kiểm thử updater thật.

### UC-005-S03 — Bằng chứng hình ảnh trên Review UI (20/11/2026)

- **Input:** Một URL `NOT_FOUND` sau BKB postcheck, có ảnh logo/OG tải qua
  bộ lấy dữ liệu an toàn và screenshot HTML cô lập từ BIR.
- **Expected:** Chỉ hồ sơ `PENDING_REVIEW` lưu ảnh raster giới hạn vào
  `output/review_assets/` cùng checksum và provenance. Không lưu ảnh của
  thương hiệu đã có BKB, không ghi BKB, không tuyên bố ảnh logo chính thức.
- **Expected:** Giao diện cục bộ có tên, loại thực thể, ảnh ứng viên,
  screenshot, nguồn và cảnh báo rõ. Ảnh chỉ phục vụ cho phiên được xác thực
  bằng token hiện có; từ chối đường dẫn ngoài output, SVG/HTML và file sai
  checksum. Hồ sơ cũ thiếu ảnh hiển thị placeholder, không tự tải lại URL.
- **TestId:** `TC-UC-005-S03-001` — Required Integration, file raster/chứng cứ.
- **TestId:** `TC-UC-005-S03-002` — Required Unit, không lưu ảnh brand cũ.
- **TestId:** `TC-UC-005-S03-003` — Required Unit, quyết định duyệt giữ nguyên.
- **TestId:** `TC-UC-005-S03-004` — Required HTTP, media chỉ phục vụ phiên UI hợp lệ.
- **TestId:** `TC-UC-005-S03-005` — Required HTTP, ảnh hỏng/checksum sai từ chối.
- **TestId:** `TC-UC-005-S03-006` — Required Unit, HTML/SVG không là ảnh review.
- **TestId:** `TC-UC-005-S03-007` — Required Unit, symlink ra BKB bị chặn.
- **TestId:** `TC-UC-005-S03-008` — Required Integration, URL → BIR → Review Assets.
- **Windows nghiệm thu:** `LiveURLs` mới và `--review-ui` có logo/screenshot
  thực tế chưa xác minh; BKB vẫn chỉ đọc. Không có Publish tự động.

### UC-005-S04 — Nhận diện thực tế, danh sách mẫu và màn con duyệt (24/11/2026)

- **Actor/đầu vào:** Người vận hành mở `ReviewUI`. Chọn một trong hai chế độ: `Nhận diện thực tế` dán URL HTTPS hoặc tên miền/đường dẫn thiếu scheme (tự bổ sung HTTPS ở backend) để chạy pipeline BIR/BKB; URL không an toàn và HTTP tường minh vẫn bị chặn; `Danh sách mẫu` đọc kết quả 1.000 URL chạy chung pipeline BIR/BKB bằng `ReviewSamples`. Không tự chạy lại thu thập/model lúc mở UI. `LiveURLs` CLI vẫn được hỗ trợ và hồ sơ đã lưu vẫn truy cập được.
- **Nhận diện hàng loạt:** Dùng cùng bộ nạp BIR/BKB và `inspect_website` như nhận diện thực tế, không nạp lại checkpoint mỗi URL, không dùng API trả phí trong batch. Mỗi URL lưu riêng tại `output/review_samples.json`; screenshot chỉ là HTML cô lập, logo ảnh thật nếu tải được. HTTP/robots/TLS/timeout trả `NOT_VERIFIED`, không tạo ảnh giả, không tự đưa mẫu vào queue. Lưu verdict BIR thật, điểm nghiên cứu, đặc trưng, precheck, tra cứu và lý do chưa kết luận.
- **Danh sách mẫu:** Combobox Có / Không có / Không rõ theo kết quả sau BIR và BKB hiển thị số lượng từng nhóm, chỉ một danh sách bên trái. Tìm tên/URL trong nhóm; chọn một website hiển thị ảnh logo/OG lớn hơn ở chi tiết (không xác minh), nút mở screenshot lớn, các dòng thông tin bên phải. Nhãn Có / Không có / Không rõ nhất quán ở combobox, danh sách và chi tiết BKB; Có chỉ là ứng viên, Không có chỉ là chưa tìm thấy, Không rõ giữ nguyên lỗi hoặc thiếu bằng chứng. Loại thực thể và các metadata kỹ thuật vẫn được lưu làm bằng chứng; bảng nhận diện chỉ giữ kết quả/ứng viên BKB, URL, verdict và điểm BIR, mô tả nếu có, tra cứu thực sự đã chạy hoặc lỗi/lý do chưa kết luận khi liên quan. Không lặp tên ứng viên BIR nếu đã có Top 5, không hiện trường loại trống, tên từ trang hay phương thức trùng lặp. Hiển thị số URL có verdict thật; mẫu metadata cũ thuộc Không rõ, không được đề xuất. Ảnh mở lớn đóng được bằng Esc/Đóng. Trên màn desktop đủ chiều cao, dashboard cố định theo viewport, chỉ danh sách website cuộn; logo/OG giữ tỷ lệ và không tràn khung, thumbnail và ảnh chi tiết có nền trung tính giúp logo trắng hoặc đen trong suốt nhìn rõ; không hiển thị tên kỹ thuật của chế độ trích xuất đặc trưng BIR nhưng giữ verdict, điểm, lỗi và dữ liệu chẩn đoán gốc. Nút mở màn duyệt luôn nằm trong khung chi tiết. Thông tin dài có thể mở đầy đủ trong hộp thoại, không mất dữ liệu. Màn hẹp hoặc thấp vẫn đọc được theo bố cục thông thường. Gộp hostname www/apex chỉ để hiển thị, không xóa mẫu hay quyết định.
- **Nhận diện thực tế:** Dán URL, bấm Nhận diện bằng BIR; hiển thị tên bước backend đang thực hiện và thời gian đã chạy trong trình duyệt, không giả lập phần trăm hoặc tự chạy lại URL. Lỗi giữ nguyên bước cuối đã nhận và lý do. Sau mỗi lượt thành công, ngay dưới mô tả hiển thị tổng thời gian xử lý backend và biểu đồ thanh thời gian từng phase thực chạy, tô đậm phase lâu nhất; không cộng trùng thời gian con, không tạo thanh cho bước không chạy hoặc bịa số khi thiếu. Hiển thị riêng thời gian render, OCR, tạo đặc trưng, ranking và SHAP nếu đo được. Kết quả Có hoặc Không rõ giữ một khung như trước. Backend dùng `inspect_website` với BIR checkpoint đã cài và BKB chỉ đọc, DINOv2 cục bộ nếu đã cấu hình; luồng tra cứu UNKNOWN hiện có. Hiển thị tên/ảnh, BIR verdict/điểm nghiên cứu chưa hiệu chuẩn, ứng viên, kết quả BKB và tra cứu. Không tự coi BIR MATCHED là danh tính đã xác minh. Với BIR gốc ở cả hai chế độ: Có chỉ khi BIR MATCHED, Brand ID có trong BKB và không mâu thuẫn; Không có (`NOT_FOUND`) chỉ khi BIR thật sự UNKNOWN, precheck không có ứng viên, tra cứu hoàn tất không lỗi/không mơ hồ và đủ hồ sơ bằng chứng; còn lại Không rõ (AMBIGUOUS, lỗi/thiếu model, dữ liệu, tra cứu, mâu thuẫn), không đề xuất. Kết quả live mới nhất nằm trong phiên, không ghi đè mẫu, không tự tạo queue. Lỗi hiển thị rõ để thử lại; không chạy hai lượt đồng thời, không nhận URL không an toàn.
- **Bổ sung đã duyệt (25/11/2026) — Text-only Ranking:** Giữ Top 5 và SHAP, không dùng Open-set. Nếu hạng 1 khớp duy nhất BKB precheck thì Có. Khi chưa khớp, dùng tra cứu độc lập đã hoàn tất, duy nhất QID có tên/host phù hợp và P856 khớp website; đối chiếu QID với BKB và kiểm tra xung đột tên/domain. QID có trong BKB, không xung đột thì Có dù hạng 1 khác; QID chưa có, precheck không có ứng viên, có hash HTML, hồ sơ discovery, screenshot cô lập và OCR không lỗi thì Không có, cho mở màn duyệt thủ công. Logo nếu tải được; không tạo ảnh giả. Hiển thị tên gợi ý, QID/P856, trích đoạn HTML (title/h1), OCR, logo và screenshot thật; giữ bằng chứng đã lưu khi mở lại màn duyệt. Thiếu bằng chứng, tra cứu lỗi/mơ hồ, xung đột hoặc thiếu ảnh yêu cầu thì Không rõ, không đề xuất; Brave đơn lẻ không đủ điều kiện mới. Trước duyệt/xuất nháp, kiểm tra lại snapshot, QID/tên và ảnh lưu; không sửa BKB hay cấp quyền staging. Quy tắc BIR gốc vẫn giữ nguyên.
- **Giải thích BIR (cả hai chế độ):** Với ứng viên đứng đầu, lưu SHAP của tầng quyết định CatBoost trên đúng vector mà policy đã dùng. Hiển thị riêng biểu đồ thanh ngang tỷ trọng |SHAP| của URL, HTML, OCR (gồm OCR và các đặc trưng ảnh hiện có) và Truy hồi & đối chiếu (gồm xếp hạng, đồng thuận, BKB) theo thang 0–100%, kèm điểm đóng góp có dấu; tỷ trọng tính bằng độ lớn đóng góp ròng của nhóm chia tổng độ lớn của bốn nhóm, không phải xác suất. Tổng độ lớn bằng 0 hoặc thiếu dữ liệu thì tỷ trọng không xác định. Bảng thông tin website riêng và danh sách Top 5 ứng viên (gồm hạng 1, giữ thứ tự ranker và điểm gốc), không gộp xếp hạng vào bảng. Text-only Ranking hiển thị tỷ trọng Softmax (%) và giữ điểm gốc trong hộp thoại như UC-002-S10; BIR gốc giữ điểm lịch sử. Đóng góp có dấu trên thang điểm thô trước hiệu chuẩn, cộng với điểm gốc tái tạo điểm thô; không phải xác suất hay bằng chứng danh tính. Giải thích ngắn về đơn vị, nguồn OCR và ngưỡng policy nằm ở chú thích tiêu đề, không thêm đoạn chữ dưới biểu đồ hay Top 5. Không đổi thuật toán BIR/BKB. Mẫu cũ hoặc lỗi giải thích hiện trạng thái thiếu dữ liệu, không vẽ thanh số 0 giả. Nút Tính tín hiệu chỉ chạy URL của sample ID đã kiểm tra qua POST có xác thực phiên/CSRF. Hiển thị toàn bộ kết quả mới (ảnh, verdict, SHAP, xếp hạng) ngay tại khung chi tiết của mẫu đang chọn, có nhãn Lần nhận diện mới; danh sách và số đếm vẫn theo báo cáo đã lưu. Kết quả mới nhất trong phiên được dùng lại khi quay về mẫu đó, không gắn SHAP mới vào verdict lịch sử, không ghi đè báo cáo mẫu hoặc tự chạy hàng loạt. Dashboard giữ bố cục cố định và cho xem đầy đủ thông tin.
- **Bố cục kết quả live:** Người vận hành thấy riêng BIR (Top 5/SHAP), tra cứu độc lập (tên gợi ý, QID/P856, trạng thái; ẩn nếu không kích hoạt), và kết luận BKB thực từ backend theo thứ tự. Gợi ý khớp không tự đổi nhãn Không rõ; HTML/OCR/mô tả/điểm thô mở qua Xem đầy đủ thông tin; biểu đồ thời gian vẫn bên dưới kết quả, cột duyệt và các màn cũ không đổi.
- **Màn con duyệt:** Với mẫu đã lưu, từ kết quả đủ điều kiện, bấm Mở màn duyệt; POST kiểm tra cookie, CSRF, ID hiện tại, trạng thái, BKB snapshot và precheck trước khi tạo `PENDING_REVIEW`. Đề xuất lặp lại mở hồ sơ cũ không tạo trùng. Với live Không có, khóa cuộn toàn trang trên desktop đủ kích thước, chia hai cột: kết quả BIR/BKB bên trái, hồ sơ duyệt bên phải (màn hẹp xếp dọc). Cột phải hiện ngay form lý do và Duyệt/Từ chối khi đủ điều kiện; bỏ nút Tạo hồ sơ duyệt. Chỉ POST quyết định hợp lệ mới lưu bằng chứng cùng quyết định, không cần lưu PENDING_REVIEW trước. Kiểm tra lại ID live, CSRF, snapshot, mâu thuẫn và quyết định cũ; không tự tạo hồ sơ. Các màn mẫu/hồ sơ cũ giữ đường dẫn đề xuất hiện có. Cột duyệt chỉ giữ tên, URL, loại thực thể, QID, lý do và hành động; bằng chứng queue đã lưu mở trong hộp thoại riêng, không thay thế kết quả live. Khi nội dung quá dài chỉ cuộn trong khung hoặc hộp thoại; màn hẹp/thấp vẫn đọc được. Màn con cũ vẫn dùng cho mẫu/hồ sơ đã lưu khi không có kết quả live phù hợp; không có tab duyệt chính. Quyết định có lý do và xuất nháp dùng luồng sẵn có; không ghi đè quyết định, không duyệt/xuất khi sample/live mâu thuẫn hoặc BKB lỗi thời. Hồ sơ cũ vẫn được bảo toàn.
- **Tiến độ và log:** `ReviewSamples` hiển thị một tiến độ tạm, tổng hợp số URL xử lý, số verdict BIR thật và tổng ba nhóm; lý do chưa kết luận lưu log chuẩn, không in từng URL. Thiếu một số verdict cảnh báo, không có verdict hoặc báo cáo sai thất bại; thành công mở dashboard cùng phiên log. Default báo một tổng hợp native unittest, Required bị bỏ qua làm gate thất bại; `ReviewUI` chỉ ghi kết quả tổng hợp của lượt nhận diện thực tế, không log URL/token và không in spam. Hai profile vận hành không thay `Default` Required.
- **Không được phép:** Không ghi BKB/Input_BIR/model, không staging, không tự cập nhật, không tự xác minh danh tính. `NOT_FOUND` không chứng minh thương hiệu mới; quyết định chỉ lưu `output/`, không quyền Publish.
- **TestId:** `TC-UC-005-S04-001` — Required Static/Unit: 1.000 URL HTTPS không trùng hostname (kể cả www).
- **TestId:** `TC-UC-005-S04-002` — Required Integration: pipeline BIR chung, ảnh thật/lỗi rõ, không tự đưa vào queue, BKB bất biến.
- **TestId:** `TC-UC-005-S04-003` — Required HTTP: lọc từng nhóm, chi tiết/ảnh an toàn, logo trong suốt giữ nguyên alpha trên nền trung tính, không hiện chế độ đặc trưng kỹ thuật BIR nhưng không mất bằng chứng gốc; có ứng viên chỉ xem, ảnh/script có session, từ chối POST duyệt sample trực tiếp.
- **TestId:** `TC-UC-005-S04-004` — Required Unit: JSON hỏng/symlink và hash ảnh sai bị chặn.
- **TestId:** `TC-UC-005-S04-005` — Required Unit: `--review-samples` độc lập, không tự duyệt/publish, không in từng URL.
- **TestId:** `TC-UC-005-S04-006` — Required HTTP/Integration: operator đề xuất sample BIR UNKNOWN đủ điều kiện NOT_FOUND, mở đúng màn con, duyệt thủ công, một hồ sơ, BKB bất biến.
- **TestId:** `TC-UC-005-S04-007` — Required HTTP/Unit: chặn sample POSSIBLE_EXISTING, thiếu verdict hoặc lỗi tải, sai ID, snapshot cũ và CSRF sai.
- **TestId:** `TC-UC-005-S04-008` — Required Unit: gộp www/apex chỉ để hiển thị, màn con dùng hồ sơ riêng, giữ quyết định cũ.
- **TestId:** `TC-UC-005-S04-009` — Required HTTP: chặn thao tác và POST duyệt giả từ mẫu có ứng viên BKB ngay tại backend.
- **TestId:** `TC-UC-005-S04-010` — Required Integration: lưu/đọc 1.000 mẫu vượt giới hạn JSON cũ, combobox đếm đủ; chỉ nhóm được chọn, không đề xuất mẫu lỗi.
- **TestId:** `TC-UC-005-S04-011` — Required Integration: chỉ gửi URL mới gọi pipeline, adapter BIR, BKB, tra cứu; không tự tạo queue.
- **TestId:** `TC-UC-005-S04-012` — Required HTTP: kết quả live, ảnh có session, chỉ Không có chia hai cột, duyệt hoặc từ chối trực tiếp bên phải, không lưu hồ sơ trước quyết định, giữ kết quả bên trái, bằng chứng hồ sơ trong hộp thoại riêng, một hồ sơ và BKB bất biến.
- **TestId:** `TC-UC-005-S04-013` — Required HTTP: chặn ID live cũ, BIR MATCHED mâu thuẫn, ứng viên BKB, tra cứu lỗi, CSRF và URL không an toàn; Có/Không rõ không hiện cột duyệt, không tạo queue.
- **TestId:** `TC-UC-005-S04-014` — Required Unit: snapshot BKB đổi chặn đề xuất live, không ghi BKB hoặc queue.
- **TestId:** `TC-UC-005-S04-015` — Required Unit: quy tắc BIR/BKB chung, MATCHED hợp lệ, UNKNOWN có/không đủ bằng chứng, lỗi/mơ hồ/mâu thuẫn.
- **TestId:** `TC-UC-005-S04-016` — Required Integration: mẫu metadata cũ/không verdict nằm Không rõ, chặn đề xuất.
- **TestId:** `TC-UC-005-S04-017` — Required Integration: checkpoint CatBoost đã cài được gọi qua pipeline hàng loạt với fixture HTML/ảnh cục bộ, lưu verdict thật, không ghi BKB.
- **TestId:** `TC-UC-005-S04-018` — Required Integration: SHAP thật từ checkpoint quyết định, đủ bốn nhóm và tái tạo điểm thô, giữ xác suất/verdict theo policy.
- **TestId:** `TC-UC-005-S04-019` — Required Unit: giải thích thiếu/lỗi/không hợp lệ không giả số và không làm đổi quyết định.
- **TestId:** `TC-UC-005-S04-020` — Required Integration: lưu và hiển thị đúng các đóng góp cùng kết quả ở hai chế độ, không đổi BKB.
- **TestId:** `TC-UC-005-S04-021` — Required Unit: tỷ trọng SHAP có dấu, trường hợp tổng bằng 0, Top 5 đúng thứ tự, bảng thông tin thiết yếu, không có đoạn chữ phụ dưới biểu đồ.
- **TestId:** `TC-UC-005-S04-022` — Required HTTP: mẫu cũ mở offline, thiếu SHAP không tạo thanh giả, HTML giữ Origin loopback khi submit form (Referrer-Policy same-origin), chặn Origin null/sai cổng/ngoài origin; POST ràng buộc sample ID/URL và CSRF, đúng một lượt nhận diện hiển thị trong cùng tab, không trộn kết quả cũ/mới; giữ nguyên báo cáo mẫu, queue và BKB.
- **TestId:** `TC-UC-005-S04-023` — Required HTTP: chỉ POST mới nạp BIR, tái sử dụng một model trong phiên, kiểm tra input trước lượt tiếp theo, ghi thời gian thực và giải phóng trạng thái bận khi lỗi.
- **TestId:** `TC-UC-005-S04-024` — Required Integration: checkpoint/BKB bị thay đổi phải chặn nhận diện khi dùng model đã nạp.
- **TestId:** `TC-UC-005-S04-025` — Required HTTP: bổ sung tín hiệu theo URL được chọn, lưu quan sát mới riêng và mở lại offline sau restart; giữ nguyên batch/ảnh gốc; không trộn điểm cũ/mới; cache hết hiệu lực khi mẫu gốc thay đổi; dữ liệu hiển thị đã lưu không tự cấp quyền duyệt.
- **TestId:** `TC-UC-005-S04-026` — Required Unit: Ranking sai vẫn giữ Top 5, tra cứu QID/P856 duy nhất phân loại Có hoặc Không có; lỗi/mơ hồ/xung đột/P856 sai đường dẫn/thiếu ảnh hoặc OCR chặn đề xuất.
- **TestId:** `TC-UC-005-S04-027` — Required Integration/HTTP: pipeline một URL với fixture HTML/logo/screenshot/OCR và tra cứu, hiển thị bằng chứng, form quyết định trực tiếp không tạo hồ sơ trước, chỉ lưu bằng chứng và quyết định hợp lệ, bảo toàn đường dẫn cũ và kiểm tra snapshot khi duyệt/xuất JSON nháp, BKB bất biến. BIR, tra cứu và kết luận BKB tách riêng; bằng chứng dài vẫn có trong hộp thoại, không đổi nhãn theo gợi ý.
- **TestId:** `TC-UC-005-S04-028` — Required HTTP: chỉ phiên hợp lệ và đúng ID lượt nhận diện đọc bước/thời gian backend đang chạy, ID khác không nhận tiến trình, POST chỉ chạy một lần; tổng và từng phase đã hoàn tất khớp thời gian backend của lượt đó, GET giữ số đo, lượt sau không mang phase cũ.
- **Windows nghiệm thu:** Chạy `ReviewSamples` cho 1.000 URL, kiểm tra số verdict BIR thực tế và ba nhóm, lỗi không phải Không có. Mở `ReviewUI` không crawl lại; chọn từng giá trị combobox và website, xem logo/screenshot; dán URL HTTPS thật, kiểm tra BIR và BKB riêng; quan sát phase thực tế khi nhận diện và biểu đồ tổng/thời gian từng bước dưới mô tả sau khi hoàn tất; kết quả ngoài BKB có cột duyệt thu gọn cùng màn hình, desktop không cuộn toàn trang, Có/Không rõ chỉ một khung; mở được đầy đủ bằng chứng, duyệt/xuất nháp không sửa BKB. Chưa xác minh runtime Windows trên cây nguồn mới.
