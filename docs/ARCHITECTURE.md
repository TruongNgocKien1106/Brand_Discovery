# Kiến trúc Brand_Discovery

**Trạng thái:** kiến trúc MVP đã định hướng; thực thi từng lát cắt, không đồng nhất code đang có với hệ thống đã tích hợp.

## Pipeline đích

```text
Website URL / HTML / screenshot / logo / bbox
       |
  Input & Logo Preparation
       |
   +---+---------------------+
   |                         |
BIR Review (3)          Logo Model Adapter (future)
   |                         |
   +------ Unified Recognition ------+
                      |
              BKB Pre-check (active snapshot)
                      |
       EXISTING / POSSIBLE_EXISTING / NOT_FOUND
                      |
           +----------+------------+
           |                       |
   Verification-only          Auto Discovery
   (no enrichment)           (new brands only)
           |                       |
           +--------- Auto Verification
                          |
               Recognition + decision history
                          |
               VerifiedBrandCandidate package
                          |
                   Mock Receiver (MVP)
                          |
                  Real BKB Updater (later)
```

## Lát cắt hiện tại (chưa xác minh Windows sau bản vá mới)

`src/brand_discovery/__main__.py` giữ CLI nhận **một URL** cho sản phẩm; tùy chọn `--links link.txt` chỉ phục vụ thử nghiệm tuần tự tối đa 10 URL HTTPS và ghi một JSON tổng hợp trong `output/`. `web.py` tiếp tục chỉ nhận HTTPS công khai, DNS pin vào IP đã kiểm tra, TLS xác thực hostname, tối đa hai redirect HTTPS cùng host/www tương đương (kiểm lại robots), giới hạn bytes/timeout và tuân thủ `robots.txt`.

`inspection.py` đọc duy nhất HTML đã tải: title, H1, `og:site_name`, description, canonical URL, logo URL và Organization/Brand JSON-LD (`name`, `industry`, `sameAs`, `logo`), tất cả đều **chưa xác minh**; không tải ảnh, truy cập liên kết hay thực thi dữ liệu của website. `catalog.py` đọc CSV `Input_BIR/BKB/brands_summary.csv` read-only, giữ nguyên Brand ID. `pipeline.py` đối chiếu hostname trước request, cập nhật ứng viên từ HTML; chỉ với `NOT_FOUND` mới tạo `discovery.candidate_profile`, có nguồn của từng trường, trạng thái chờ xác minh độc lập. Nhánh có BKB candidate chỉ tra cứu, không chủ động khám phá làm giàu thương hiệu cũ.

Adapter ONNX tại `recognition.py` chỉ nhận **local ONNX export** do người vận hành chủ động chỉ định bằng `--bir-model-dir` và/hoặc `--logo-model-dir`, không tải model tự động. Mỗi thư mục có `manifest.json` và `model.onnx`; manifest xác thực SHA-256, bảng Brand ID thuộc BKB, preprocessing RGB/NCHW, và ngưỡng/nguồn calibration nếu có. Nếu thiếu model, không tải ảnh và trả `UNAVAILABLE`. Nếu có model, `web.py` dùng lại HTTPS/DNS-pin/TLS/robots/redirect-same-host cho tối đa 4 logo hints; chỉ đọc một ảnh raster hợp lệ tối đa 2 MiB, không lưu lên đĩa. Model inference chỉ dùng CPU và không sửa dữ liệu BKB. BIR/Logo chạy đồng thời khi cả hai được cấu hình.

Kết quả hai model đồng thuận trả `recognition.MATCHED` **ở mức dự đoán model**, không phải xác minh website; nếu hai Brand ID bất đồng trả `AMBIGUOUS` và không cộng điểm giữa model. Nếu thiếu calibration, không đủ ảnh hoặc một model lỗi, giữ `UNKNOWN`/`UNAVAILABLE` tương ứng. Brand ID do model đề xuất chỉ làm tăng `POSSIBLE_EXISTING`, không tạo `EXISTING`, không tự bổ sung thương hiệu và không cho phép staging. **Inference parity của BIR Review (3) và Logo Model thật vẫn chưa xác minh**; checkpoint BIR `.cbm` đã có nhưng không có trọng số DINOv2 encoder hoặc screenshot/OCR đúng phân phối huấn luyện, còn Logo Model không có ONNX export đã xác thực. Không tạo giả model và không chọn ngưỡng tùy tiện.

BKB ban đầu không có official domain/alias được xác minh trong bảng tổng hợp. Không được lấy logo, domain hoặc tên tự khai từ website làm bằng chứng danh tính độc lập. Đối chiếu trùng tên chỉ trả `POSSIBLE_EXISTING`, không bao giờ khẳng định `EXISTING` ở lát cắt này. Không cấu hình bất kỳ model nào thì lớp Recognition báo `UNAVAILABLE`, không tự dự đoán `MATCHED`. Lát cắt đầu không kết luận brand mới hoặc đưa staging.

## Ranh giới, an toàn và deferred

- `Input_BIR` và Kaggle Review (3) chỉ đọc; không đưa brand_labeled nhãn thật vào inference.
- Loại URL HTTP, IP literal, local/private DNS, credential URL, non-443 port, redirect tự động và file quá lớn. Một trang HTML tối đa 2 MiB, robots tối đa 64 KiB; giới hạn hai HTTPS redirects của trang cùng host/www, kiểm tra robots lại; riêng robots.txt theo tối đa năm HTTPS redirects cùng host/www, áp dụng quy tắc cho host ban đầu. Location HTTP của HTML/robots chỉ được thử bằng HTTPS sau khi xác thực đích, không thực hiện HTTP downgrade. Redirect sang host khác, URL nội bộ hoặc robots không truy cập được phải fail-closed.
- Logo URL tìm được là manh mối. Khi có model ONNX được cấu hình, có thể tạm tải một ảnh raster đã kiểm tra bảo mật và tính SHA-256 để inference; không ghi ảnh vào nguồn, không xác minh quyền sở hữu hoặc bàn giao asset.
- Sau này xác minh thực nghiệm parity cho checkpoint BIR/Logo đã export, bổ sung bbox crop, nguồn Wikidata/Search API, independent verification, giao diện mock receiver và snapshot sync. Cần kiểm thử từng ranh giới, không coi kế hoạch là chức năng hiện hành.
- Các cập nhật BKB an toàn được đồng bộ cho Pre-check chỉ sau kích hoạt và xác minh snapshot; BIR frozen reference không đổi.

## BIR CatBoost research adapter (bổ sung; chưa phải production)

`src/brand_discovery/bir_research.py` cung cấp một đường chạy **tùy chọn**
`--bir-review-dir` song song với ONNX BIR/Logo Model đã có. Chỉ nạp đúng bản
gói suy luận đã kiểm tra SHA-256, mọi module Python được xác minh trước import.
`models/bir/` giữ đúng 16 file inference và `MANIFEST.json` gốc (2 checkpoint,
2 index NPZ, thư viện brand, schema, policy và 9 module Python). Runner gọi
`model_setup.py` để trích đúng tập này từ ZIP Review (3) cục bộ đã ghim SHA-256,
chỉ khi chưa có thư mục đích. Sau khi cài đặt không còn phụ thuộc ZIP hoặc thư
mục training giải nén; không ghi đè gói có sẵn, không train hoặc tải mạng.
Mọi file inference phải khớp manifest gốc; file training-only có thể vắng mặt,
nhưng file được cung cấp vẫn phải khớp hash. Thư mục `models/dinov2-small/`
được quản lý riêng và không tự tải. Dùng `bir_zip_open_brand_library.csv` làm dữ liệu **đặc trưng**,
còn catalog BKB của ứng dụng tiếp tục tham chiếu
`Input_BIR/BKB/brands_summary.csv`; cùng kiểm tra hash và Brand ID nguồn.

`CatBoostRanker` chấm 31 đặc trưng BIR từ URL, HTML và logo raster được tải
an toàn. `CatBoostClassifier` sử dụng 23 meta features cùng policy nguyên bản.
Nếu có DINOv2-small đúng revision được cung cấp ở đĩa cục bộ, adapter có thể
nạp các vector BKB tham chiếu và thực thi encoder theo preprocessing gốc;
không tải model từ Internet. Nếu không có encoder, trường DINOv2 không có
bằng chứng và kết quả chỉ là research với classic-logo features.

Đầu vào hiện tại không phải screenshot đầy đủ và không có OCR đúng dữ liệu
training. Vì vậy raw `research_decision` có thể là `MATCHED` nhưng kết quả
`recognition` **luôn giữ `UNKNOWN`** cho BIR CatBoost; không cập nhật pre-check
qua model research, không tự tạo `EXISTING`, không staging. Muốn ra quyết định
sản phẩm phải bổ sung screenshot/OCR thực và đánh giá lại trên tập độc lập theo
mục tiêu UC đã duyệt.

## Lát cắt thị giác BIR (giới hạn nghiên cứu)

`visual_capture.py` chụp ảnh 1280×720 từ **HTML đã được tải an toàn** bằng
Playwright Chromium cô lập. Trình duyệt không điều hướng đến URL, tắt JavaScript
và Service Worker, chạy offline và chặn mọi request phụ bằng route-abort; ảnh
chụp chỉ tồn tại trong bộ nhớ và được kiểm tra định dạng, kích thước, SHA-256.
Do thiếu CSS/ảnh/script tải từ mạng, đây là bản render HTML cô lập, **không phải
screenshot pixel-equivalent của website thật hoặc dữ liệu huấn luyện**.

Tesseract OCR trên ảnh đó cung cấp `ocr_text` cho `PageInput`; nếu thiếu engine
phải ghi `BIROCRError`, không dùng HTML giả làm OCR. BIR ưu tiên screenshot nếu
render được, còn khi render thiếu thì giữ đường logo-only và ghi lỗi. Nếu không
có logo nhưng screenshot có, BIR vẫn có thể thử nghiên cứu. DINOv2 dùng chính
`_LocalDinoEncoder` và `CombinedIndex` gốc khi có snapshot cục bộ đúng
revision/hash trong `models/dinov2-small`; thiếu trọng số thì ghi
`NOT_CONFIGURED`, không tải tự động. `research_decision` không được nâng thành
quyết định danh tính; BKB vẫn chỉ đọc. `LiveURLs` báo riêng từng tín hiệu
thị giác, OCR và DINO bên cạnh trạng thái tải/truy vấn BKB.

## Bằng chứng cho từng URL khi chạy thật (bổ sung hiện tại)

`run.ps1 -Profile LiveURLs` là đầu mối thực thi kiểm chứng website end-to-end.
Sau khi toàn bộ kiểm thử Required offline đạt, runner gọi CLI hiện có với
`--links link.txt` đúng một lần. CLI phụ trách tách kết quả từng URL và tạo
thông tin chẩn đoán; runner nhận các dòng `[LIVE_CASE]`/`[LIVE_SUMMARY]`,
đối chiếu số case trong JSON với kết quả tiến trình và lưu vào log chuẩn duy
nhất. Nếu một phần batch không xác minh được, bước runtime phải FAIL. Các
luồng stdout/stderr phụ chỉ là tệp tạm, không tạo log lâu dài thứ hai.
Report JSON nằm trong `output/`.

Profile quan sát hai checkpoint CatBoost thật trên website cung cấp ảnh logo
raster hợp lệ. Chưa có screenshot/OCR tương đương dữ liệu huấn luyện, cũng
không tự nạp DINOv2 khi thiếu snapshot cục bộ đã xác minh. Điểm model chỉ là
manh mối nghiên cứu. Lỗi mạng thực tế (ví dụ GitHub vượt giới hạn HTML) được
giữ nguyên ở case tương ứng, không nới quy tắc an toàn và không xóa kết quả
của các website khác. Ngay cả khi HTML lỗi, pre-check BKB dựa trên hostname
vẫn có thể báo ứng viên nhưng không coi đó là danh tính đã xác minh.

## Embedding Retrieval + Cache (bổ sung, research_only)

Dùng `bir_zip_open_dinov2_reference.npz` nguyên gốc (14.708 vector / 7.186
Brand ID được bao phủ), kiểm tra revision và snapshot BKB trước khi dùng.
DINOv2 tạo vector 384 chiều từ các region proposal của screenshot/logo,
chuẩn hóa cosine rồi truy hồi Top-K tối đa 50; kết hợp nhánh visual với nhánh
text/classic logo bằng `CombinedIndex` đã có, tiếp tục dùng đúng schema 31
đặc trưng Ranker và 23 đặc trưng Decision CatBoost. Các Brand ID chưa có
vector không bị loại khỏi nhánh classic; không xây BKB mới từ cache.

`model_setup.py` chỉ tải ba file checkpoint DINOv2 từ commit đã khóa khi người
dùng chủ động chọn `--prepare-bir-dinov2`; không chạy khi apply/Required hoặc
trong `LiveURLs`. `embedding_cache.py` chỉ lưu vector float32 đã kiểm tra
checksum nguồn ảnh/model/preprocessing trong `output/embedding_cache/`;
không chứa ảnh gốc, nhãn chân lý hay sửa `Input_BIR`. Cache hỏng hoặc path
symlink/junction phải lỗi rõ ràng, không được dùng vector không tin cậy.
Mỗi URL lưu Top-5 cosine, coverage, cache hit/miss, thời gian tạo feature.

Giới hạn: trọng số 88 MB cần tải một lần qua Internet và `torch`/`transformers`
cho inference; cache chỉ tránh chạy encoder trên ảnh *trùng nội dung*, không
tránh thời gian nạp model mỗi quy trình Python mới. Bằng chứng DINOv2,
website tự khai, OCR và screenshot cô lập đều không phải xác minh danh tính;
BIR tiếp tục `research_only`, product `UNKNOWN`, `ready_for_staging=false`.

## Profiling và kiểm tra chất lượng truy hồi (chẩn đoán, không đổi model)

`metrics.py` dùng `time.perf_counter_ns()` để ghi wall-time theo công đoạn.
`pipeline.py` đo fetch HTML, parse metadata, lookup BKB, recognition và
`total_case_ms`; `recognition.py` đo fetch logo, render Chromium, OCR,
model inference. `BirResearchModel` báo feature build, CatBoost rank/decision,
DINO encoder và cache I/O riêng. `run.ps1` tiếp tục chạy Required trước
LiveURLs, in `[LIVE_TIMING]` sau `[LIVE_SUMMARY]` và ghi process wall-time
vào log chuẩn; đây là hai phép đo không được cộng trùng.

`visual_capture.py` vẫn chạy browser offline và chặn tất cả request phụ;
chỉ retry một lần đối với timeout/đóng sớm ở khởi động browser. Lỗi từng
stage được trả bằng mã đã định nghĩa, không ghi nguyên văn exception/page.
Nếu render không thành công, nhánh logo-only chỉ mang giá trị nghiên cứu,
không được dùng làm website ownership signoff.

`bir_research.py` thống kê số nhóm vector tham chiếu **trùng đúng bytes** giữa
Brand ID khác nhau từ NPZ frozen. Với Top-K có nhiều cosine gần 1.0,
`quality_status` cảnh báo nguy cơ trùng đặc trưng (không tự loại ứng viên,
không coi similarity là xác suất). Báo cáo giữ `identity_verified=false`,
`ready_for_staging=false`; BKB không bị ghi và không huấn luyện lại CatBoost.

## Tra cứu mang khi BIR UNKNOWN (2026-11-19)

Lát cắt nay nối tiếp pipeline URL -> BIR -> BKB/Discovery đã được duyệt.
Chỉ khi BIR trả quyết định nghiên cứu `UNKNOWN` (không phải chỉ vì
`recognition.status=UNKNOWN` được giữ để bảo vệ) thi `pipeline.py` mới gọi
`online_search.py`. Nếu BIR không thể chạy vì thiếu ảnh hợp lệ, hệ thống cũng
có thể tra cứu có giới hạn. BIR nghiên cứu `MATCHED` không tự động gọi API.

Wikidata is the primary entity source: at most two `wbsearchentities`
queries followed by six property-scoped `wbgetclaims` calls for `P856`.
Fetching all claims with `wbgetentities` is no longer used because the
Mozilla/Python live run exceeded the fixed JSON size cap.
Brave Search is an opt-in **fallback** only when Wikidata has no P856 claim
matching the submitted hostname. Brave queries use the name, never the
untrusted submitted hostname. Search-ranked URLs are only candidate hints;
neither a Brave Top-1 hit nor a P856 statement establishes site ownership. `web.py` chỉ chấp nhận hai endpoint HTTPS cố định, kiểm tra IP
công khai/DNS, TLS, giới hạn dung lượng và từ chối redirect. Không mở các
URL do kết quả tìm kiếm cung cấp.

Nếu QID đã có trong BKB, tên thực thể và hostname P856 đều khớp, he thong
chỉ thêm một ứng viên `POSSIBLE_EXISTING` kèm nguồn `wikidata_p856_domain_hint`.
Đó là khai báo từ bên thứ ba, **không phải xác minh quyền sở hữu website**.
Nguồn tìm kiếm được ghi riêng trong `online_search` va hồ sơ Discovery khi
cần; không viết BKB, không gán `EXISTING`, không staging.

`LiveURLs` in trạng thái/số lượng bằng chứng từng URL và tổng kết Search.
Nếu cần search nhưng tất cả API thất bại, nhưng HTML vẫn tải được, nhóm
`online_search_summary` phải báo `PARTIAL_NOT_VERIFIED` va live gate FAIL;
không đổi lỗi mạng thành PASS. Required tests offline chỉ dùng fake provider.

### Domain evidence boundary (2026-11-19)

`online_search.domain_evidence` distinguishes an exact P856 hostname claim
from an unverified search listing. Each Wikidata QID has a separate detail
fetch status and source URL. A domain lookalike (including a malicious
subdomain or similarly spelled hostname) never counts as an exact match.
`POSSIBLE_EXISTING` requires existing BKB QID plus identical BKB entity name
and a Wikidata P856 hostname claim; it is never `EXISTING`. If any Wikidata
details call fails, the online search is `PARTIAL` and the live Search gate
fails, while already gathered evidence is retained. No API response or result
URL is treated as a verified organization-to-domain binding. Organization
relation traversal and independent trusted-domain attestations remain future
verification work. BKB and model weights are strictly read-only.

## Phân giải thực thể khi nhiều QID cùng khai báo một domain (2026-11-20)

`entity_resolution.py` chỉ dùng kết quả Wikidata đã lấy và bảng quan hệ
`Input_BIR/BKB/brands.csv` **đọc tại chỗ, không ghi**. Bộ phân giải ghi ba loại
bằng chứng tách biệt: QID/tên/mô tả tìm kiếm, đường dẫn URL được khai báo qua
`P856`, và quan hệ từ snapshot BKB. Không thêm request mạng mới.

- Phân loại đường dẫn `EXACT_PATH`, `SITE_ROOT`, `CLAIMED_SECTION`,
  `HOST_ONLY_OTHER_PATH`, `NO_HOST_MATCH`. Khai báo `P856` cho `/MPL/` không
  được coi là khai báo homepage `/en-US/` của cùng tổ chức.
- Gợi ý loại thực thể `ORGANIZATION`, `PROGRAMMING_LANGUAGE`,
  `LICENSE_OR_LEGAL_RESOURCE`, `WEBSITE_RESOURCE`, v.v. chỉ suy ra có ghi nguồn
  từ **label/description Wikidata**. Không giả vờ đã tra `P31` hoặc đã xác minh
  loại thực thể. Bất đồng hoặc cùng điểm thì `AMBIGUOUS`, không chọn bừa QID.
- Chỉ mục quan hệ địa phương giữ nguyên `CORPORATE_LINK`, `BRAND_LINK`,
  `OPERATED_BY`, v.v.; `UNVERIFIED` không được dùng làm manh mối. Quan hệ
  `Q169925` → `Q138241` là gợi ý giữa **Mozilla Corporation** và **Mozilla
  Foundation**, không được gộp thành cùng Brand ID.
- `entity_resolution.primary_entity_qid` chỉ là ứng viên biểu đạt website.
  `precheck.POSSIBLE_EXISTING` là một câu hỏi khác: QID phải có trong BKB,
  tên trùng với BKB, domain khớp và P856 không chỉ trỏ đến đường dẫn nguồn tài
  liệu khác. Hai QID cùng domain không đồng nghĩa cùng thương hiệu.
- Brave Search vẫn là nguồn ứng viên bổ trợ khi **không có P856 trực tiếp**;
  P856 cùng host nhưng thuộc tài liệu con không được ngăn fallback. Dữ liệu
  Search/URL/quan hệ BKB không thể tự tạo `EXISTING`, `MATCHED`,
  `identity_verified=true` hoặc `READY_FOR_STAGING`.

Terminal sẽ in `SearchResolution`, `SearchPrimaryQid`, `SearchPrimaryRole`,
`SearchPrimaryPath` khi Search được kích hoạt. JSON giữ danh sách có thứ tự,
đường dẫn, loại gợi ý và quan hệ cho từng QID. Tốc độ và chất lượng xác minh
trên Windows vẫn cần kiểm chứng bằng `LiveURLs` sau khi áp dụng bản vá.

## Manual candidate queue boundary (2026-11-20)

The user has narrowed Auto BKB Update intent: its immediate interface is a
**human-reviewed candidate list**, not a background writer to BKB. The
Brand_Discovery-owned `review_queue.py` produces only
`output/pending_brand_reviews.json` from final `precheck.NOT_FOUND` profiles.
The queue deduplicates per website host; this is an observation key, **not**
entity equivalence or a verified brand/domain association. Failed fetches and
BKB `POSSIBLE_EXISTING` are excluded from the new-brand queue. Source page
hints, Wikidata QIDs/P856 and hashes are retained with explicit
`UNVERIFIED_NEEDS_INDEPENDENT_REVIEW` status.

Queue states are `PENDING_REVIEW` -> explicit operator `APPROVED_FOR_FURTHER_VERIFICATION`
or `REJECTED_BY_OPERATOR`. Re-running the URL **cannot undo a decision**.
The review CLI is standalone and offline. Its local decision audit is not
authenticated, so it does not supply independent identity verification or
future receiver authorization. No transition grants `ready_for_staging`,
`identity_verified`, new BKB Brand ID, source CSV mutation, or activation.
The external updater/staging owner must be integrated only after a separate
approved handoff contract with authenticated review and verification evidence.

## Local operator review screen boundary (2026-11-20)

`src/brand_discovery/ui/` is the one canonical shared UI owner. Its
`reviews.py` serves the only review screen on a random loopback TCP port;
`python -m brand_discovery --review-ui` opens it explicitly, never as a
side effect of tests or LiveURLs. The GET view reads only the existing queue,
HTML-escapes untrusted candidate data, and displays evidence/provenance.
The POST decision requires an ephemeral local session cookie and CSRF token,
and calls the existing `PendingBrandReviews.decide()` method with a mandatory
review note. Existing decisions cannot be overwritten from the UI. The UI
cannot infer verified identity, stage, publish or modify the frozen BKB.
This local single-user screen has no authenticated operator identity and
must not be used as a remote approval authorization gate.

## Manual BKB change request — ranh giới bản nháp (20/11/2026)

`src/brand_discovery/bkb_handoff.py` là thành phần riêng cho **đề xuất** cập
nhật BKB từ hồ sơ đã duyệt. UI `src/brand_discovery/ui/reviews.py` chỉ hỗ trợ
nhập/chỉnh hồ sơ, chọn `CREATE_BRAND` hoặc `LINK_EXISTING`, hiển thị preview và
xác nhận xuất gói JSON. Không có mã nào ghi vào BKB gốc hoặc gọi updater.

Bản nháp được xuất sang `output/bkb_change_requests/<candidate_id>.json`, mang
hash nội dung, provenance, cảnh báo trùng, quyết định xét duyệt cục bộ, và mọi
cờ xác minh/đăng tải đều là `false`. Tạo mới với QID đã có trong BKB bị chặn;
liên kết phải chỉ ra Brand ID đang có. Snapshot BKB thay đổi giữa các lượt
preview/xác nhận phải dừng, không dùng nội dung review cũ để ghi vào snapshot
mới. Đề xuất trùng tên chỉ được đánh dấu, không tự gộp. Một file đã xuất không
được âm thầm ghi đè bởi đề xuất khác.

**Boundary:** Đây là hợp đồng dữ liệu nháp phía Brand_Discovery; chưa phải
hợp đồng tiếp nhận đã duyệt của Auto BKB Update. Phần xác minh độc lập,
quyền người duyệt, cấp ID, lưu logo, staging, activation và rollback vẫn thuộc
updater. Giao diện cục bộ không có xác thực danh tính người duyệt nên không
được dùng làm quyền Publish. Không tự suy ra `ready_for_staging=true` từ
`APPROVED_FOR_FURTHER_VERIFICATION`.

## Review visual evidence boundary (20/11/2026)

Review evidence uses a short-lived in-memory buffer shared by the URL pipeline
and the review collector. Only `NOT_FOUND` profiles accepted into the pending
queue persist a sanitized raster image from the previously fetched model input
and an isolated offline HTML screenshot. Files are bounded, re-encoded to PNG
or JPEG and stored by opaque candidate ID under `output/review_assets/` with
SHA-256 and source-mode metadata; originals are not written to BKB. The
existing single shared UI owner `src/brand_discovery/ui/` serves local images
only after checking browser session, queue membership, immutable asset name,
size and checksum. No remote `<img src>` is allowed; additional URL hints
remain voluntary links with unverified provenance.

Review asset selection is **not** a BKB update: the draft-only handoff may
reference local evidence but cannot allocate a Brand ID, certify the official
domain or activate a BKB snapshot. On old queue rows with no retained assets,
the UI shows an explicit missing-evidence state until a new `LiveURLs` run.

## Dashboard hai chế độ nhận diện và màn con duyệt (2026-11-24)

- `src/brand_discovery/review_samples.py` giữ quyền thu thập 1.000 website có giới hạn an toàn (100 URL cũ + 900 hostname trong `review_sample_domains.txt`, nguồn Majestic Million qua MISP bản 20261123, CC BY 3.0). Lưu JSON có giới hạn 16 MiB tại `output/review_samples.json` và ảnh `sample-*` riêng; giữ kết quả từng URL, kể cả lỗi. Các URL được chạy chủ động qua profile `ReviewSamples` (`--review-samples`); dùng chung `BirWebsiteRecognizer` với chế độ một URL; nạp checkpoint/BKB một lần cho cả batch, gọi `inspect_website` từng URL, lưu verdict BIR thật, ứng viên, điểm, đặc trưng, precheck, tra cứu và lý do phân nhóm. Batch dùng tra cứu Wikidata có giới hạn, không gọi fallback trả phí, không tự gửi hàng chờ duyệt.
- Canonical UI: `src/brand_discovery/ui/`, với `reviews.py` sở hữu CSS, JavaScript, các thành phần danh sách–chi tiết, combobox, hộp thoại ảnh, điều hướng và kiểm tra phiên. Không thêm UI framework hoặc shared asset từ mạng.
- `/?tab=recognition` (mặc định) là `Danh sách mẫu`. Nối sample và queue theo hostname `www` **chỉ để hiển thị**, không gộp dữ liệu bền vững. Combobox Có / Không có / Không rõ có bộ đếm, server chỉ render nhóm được chọn; tìm trong nhóm, chọn website bên trái, chi tiết bên phải. Trên desktop đủ chiều cao, workspace khóa theo viewport và chỉ danh sách website cuộn; khung chi tiết giữ nút duyệt, mở hộp thoại thông tin đầy đủ khi không đủ chỗ. Trên màn hẹp hoặc thấp giữ luồng bố cục đọc được. Ảnh logo/OG giữ tỷ lệ trong khung; screenshot là nút mở ảnh lớn dùng HTML dialog, hỗ trợ Esc và quay lại. Một bảng ánh xạ nhãn Có / Không có / Không rõ dùng chung cho combobox, danh sách và chi tiết BKB; lý do lỗi và ứng viên hiển thị riêng. Loại thực thể là gợi ý nguồn, không phải lớp BIR. Báo cáo có `recognition_contract=BIR_BKB_V1`; mẫu cũ không verdict BIR thuộc Không rõ, không được đề xuất. Dashboard đếm riêng số URL có verdict thật.
- `/?tab=live` là `Nhận diện thực tế`: GET không chạy model hoặc mạng; POST `/recognize` có cookie, CSRF, Origin/Host, giới hạn URL HTTPS và chỉ một lượt đang chạy. POST live chuẩn hóa tên miền thiếu scheme thành HTTPS trước khi gọi validator; validator mạng, mẫu đã lưu, API và giới hạn TLS không đổi. `src/brand_discovery/live_review.py` điều phối `inspect_website`, adapter BIR đã cài ở `models/bir`, BKB cố định, DINOv2 cục bộ nếu có manifest, HTML cô lập và luồng tra cứu UNKNOWN hiện có. CLI và UI dùng chung cấu hình tra cứu trong module này. Không tải model, không train lại. Kết quả và ảnh raster kiểm tra được giữ cho lượt mới nhất trong phiên loopback; không ghi sample hay tự tạo queue. Hai chế độ dùng chung `classify_bir_bkb`: Có khi BIR MATCHED, Brand ID có trong BKB và không mâu thuẫn; Không có khi BIR UNKNOWN thật, precheck không có ứng viên, tra cứu hoàn tất không lỗi/không mơ hồ và đủ hồ sơ bằng chứng; còn lại Không rõ. Hiển thị verdict/điểm nghiên cứu BIR và precheck BKB riêng. Không nâng điểm nghiên cứu thành xác minh danh tính.
- POST `/propose` gọi `PendingBrandReviews.propose_sample(sample_id)` với các kiểm tra hiện có, hoặc dùng quan sát live đúng ID phiên, kiểm tra lại BKB snapshot/precheck, không mâu thuẫn với sample hiện có rồi dùng `PendingBrandReviews.collect` và `ReviewEvidenceBuffer` để lưu bằng chứng. Chỉ tạo `PENDING_REVIEW` theo hành động rõ ràng; trùng host www/apex giữ hồ sơ/decision trước đó. ID live cũ, thiếu/mâu thuẫn bằng chứng hoặc snapshot thay đổi bị từ chối. Không sửa báo cáo 1.000 mẫu.
- Màn con duyệt là `/?tab=review&id=...`. Khi có kết quả live Không có phù hợp với hồ sơ, màn nhận diện chia hai cột: kết quả hiện tại bên trái, quyết định trực tiếp và xuất nháp bên phải. Màn hẹp xếp dọc. Có và Không rõ giữ bố cục một khung. Live đủ điều kiện hiện form quyết định trực tiếp với ID quan sát. POST `/decision` kiểm tra lại phiên, ID, snapshot và mâu thuẫn, sau đó dùng queue owner lưu bằng chứng và quyết định trong một lần ghi queue; không tự tạo khi nhận diện, không cần POST `/propose` trước. Đường dẫn `/propose` cũ giữ cho mẫu/hồ sơ tương thích. Hồ sơ lưu dùng nguồn/ảnh riêng; không có kết quả live phù hợp thì giữ màn con hồ sơ với nút quay lại như trước. Không có tab duyệt chính. POST `/decision`, `/preview`, `/export` dùng ranh giới queue cũ; mẫu có ứng viên, live mâu thuẫn hoặc snapshot lỗi thời chặn thao tác tại backend. `BkbHandoffDrafts` vẫn sở hữu bản nháp. Ảnh live chỉ được cấp trong phiên có ID hiện tại; ảnh mẫu/queue tiếp tục qua kiểm tra hash và session.
- `bir_explanation.py` giải thích tầng quyết định CatBoost cho ứng viên đứng đầu từ vector policy thực tế (SHAP điểm thô trước hiệu chuẩn, không phải tỷ lệ xác suất). Ánh xạ đủ đặc trưng vào URL, HTML, OCR (gồm đặc trưng ảnh), Truy hồi & đối chiếu (gồm ranker, độ đồng thuận và BKB); ranker là tín hiệu hỗn hợp, không quy hết về từng nguồn. Lưu `decision_explanation` bên cạnh kết quả BIR, giữ nguyên model/policy, điểm và phân nhóm. UI dùng chung cho mẫu/live: biểu đồ thanh ngang tỷ trọng độ lớn SHAP ròng theo nhóm (0–100%, không phải xác suất), điểm có dấu; bảng thông tin và Top 5 ứng viên theo thứ tự ranker là các khu vực riêng. Dữ liệu cũ/lỗi hiện trạng thái thiếu SHAP thay cho biểu đồ rỗng. Nút Tính tín hiệu dùng POST /recognize xác thực phiên/CSRF và đối chiếu sample ID/URL đã lưu. HTML trả Referrer-Policy: same-origin để form POST giữ Origin loopback, không gửi referrer sang website khác; backend tiếp tục từ chối Origin null/sai cổng/ngoài origin. Màn chi tiết hiển thị toàn bộ quan sát mới gắn với mẫu được chọn. `RefreshedSampleStore` lưu riêng kết quả và SHAP trong `output/review_sample_refreshes.json`, dùng SHA-256 của bản ghi mẫu gốc để nhận biết cache cũ; ảnh mới có ID `refresh-` riêng, không ghi đè ảnh mẫu. Mở lại dashboard đọc offline kết quả đã lưu; dữ liệu cache chỉ để hiển thị và không tự cấp quyền duyệt. Nếu cần duyệt từ cache thì phải nhận diện live; kết quả mâu thuẫn chặn đường duyệt cũ. Danh sách và bộ đếm nhóm vẫn theo tập mẫu gốc, có thêm bộ đếm mẫu có giải thích. Không trộn SHAP mới với ảnh/verdict cũ, không chạy batch. Bảng chính giữ thông tin nhận diện cần thiết; nguồn/metadata còn lại lưu nguyên trong dữ liệu. Chú giải kỹ thuật đặt tại tiêu đề, không có đoạn chữ thừa dưới biểu đồ và Top 5. Mở UI không tự nhận diện lại.

- Live dashboard: khóa cuộn toàn trang ở viewport desktop đủ kích thước, chỉ cho cuộn trong từng khung nếu nội dung dài; cột duyệt gọn giữ thông tin nhận dạng và hành động, bằng chứng hồ sơ đã lưu mở bằng hộp thoại. `ui/live_timing.py` trình bày các khoảng phase không chồng lặp do handler `ui/reviews.py` đo từ cùng bộ đếm monotonic của lượt POST, tổng thời gian xử lý backend và thời gian con đã đo (render/OCR, đặc trưng/Ranking/SHAP). Bộ đếm reset theo lượt, không chạy inference từ GET và không suy ra thời gian thiếu. Các số đo Text-only chỉ là chẩn đoán, không thay đổi đầu vào, điểm hoặc checkpoint. Không cộng thời gian con vào tổng lần nữa.
- `scripts/run.ps1` giữ `Default`, `LiveURLs`, `ReviewSamples`, `ReviewUI` như hiện có; `ReviewUI` khởi chạy dữ liệu đã lưu, chỉ chạy nhận diện khi gửi URL. `ReviewSamples` xác nhận số verdict và tổng ba nhóm từ JSON, ghi lý do chưa kết luận vào log chuẩn, hiển thị tiến độ tạm `Write-Progress` và một tổng hợp. Thiếu verdict cảnh báo; không có verdict hoặc báo cáo sai thì thất bại. Thành công mở dashboard trong cùng phiên log. `ReviewUI` không crawl lại. Trong một phiên dashboard, model BIR được nạp ở POST đầu tiên và tái sử dụng cho các POST tuần tự sau khi kiểm tra lại checksum gói inference, BKB và encoder cục bộ. Tiến độ hiển thị theo bước thực tế và thời gian đã chạy. `ui/reviews.py` dùng lại callback tiến độ hiện có: POST `/recognize` mang ID ngẫu nhiên của lượt nhận diện; GET `/recognition-progress` chỉ trả phase, thời gian và trạng thái chạy cho phiên hợp lệ và đúng ID. UI đọc trong khi POST đang chạy, không gọi lại inference; CSP chỉ cho kết nối cùng origin. Mỗi lượt có một dòng tổng hợp thời gian trong log chuẩn. `Default` dùng kết quả native unittest, Required bị bỏ qua làm gate thất bại. Các profile vận hành không thay thế Required Default.
- **Chưa có quyền:** Không xác minh danh tính tự động, không staging, không ghi `Input_BIR`, không sửa model, không gửi tới Auto BKB Update. Giao diện loopback không xác thực danh tính người duyệt.

## Đánh giá BIR có nhãn — outer-test lịch sử và tái chạy (2026-11-24)

- `bir_evaluation.py` chỉ đọc ba artifact ghim SHA-256 trong ZIP huấn luyện gốc (`summary`, `split_manifest`, `predictions`) và label index ghim SHA-256. Kiểm tra coverage, cohort, source sample ID và group–outer fold trước khi tính chỉ số. Không import trainer, gọi CatBoost hay crawl. Kết quả thuộc grouped nested CV (5 outer/3 inner); checkpoint xuất cuối đã refit nên không được dùng như checkpoint test của từng fold.
- `ui/evaluation.py` trình bày đánh giá chỉ đọc, mặc định tại `/?tab=evaluation` khi khởi chạy `ReviewUI`. Giữ tab `Nhận diện thực tế`; đường dẫn `/?tab=recognition` vẫn đọc báo cáo mẫu cũ khi truy cập rõ ràng, nhưng không còn là tab mặc định. Không xóa báo cáo cũ hoặc kiểm thử cũ. Đọc một snapshot archive hợp lệ mỗi phiên; không chạy model để xem chỉ số.
- 1.964 mẫu gồm 1.613 dự đoán outer-test, 351 loại trước CV; 25 Có BKB chưa ánh xạ ID. Giữ cả mẫu loại trong Không rõ. Accuracy nhận diện đúng ID hoặc từ chối đúng khác với phân loại Có/Không đúng; mơ hồ/lỗi không tính đúng. Top 1/5 dùng mẫu Có BKB ánh xạ ID. Artifact chỉ lưu nguồn hỗ trợ ứng viên, không lưu tỷ trọng SHAP outer-test; hiện nguồn thực thay vì số giả. SHAP vẫn được tính trong suy luận thực tế. Screenshot cục bộ được kiểm tra tiền tố SHA-256 và qua raster guard; URL cục bộ chỉ để hiển thị. Không dùng HTML gốc trong browser hay cấp quyền duyệt từ ground truth/test.
- Profile `ReviewEvaluation` đã được duyệt để tái chạy có chủ đích, không chạy khi mở `ReviewUI` hoặc Default. `bir_cv_replay.py` xác minh ZIP và corpus cục bộ, kiểm tra đúng admission/split gốc và tập group train/test không giao nhau ở cả outer và inner fold, dùng tham chiếu BKB đóng băng và encoder cục bộ. Mỗi outer fold fit ranker trên inner-train, chọn từ inner OOF, fit decision và ranker outer-train, sau đó dự đoán outer-test. Không refit toàn tập, không ghi checkpoint triển khai/BKB, không crawl hoặc tải model.
- Split replay giữ nguyên manifest gốc. Nếu bản scikit-learn mới đổi ánh xạ shuffle nhóm so với 1.6.1, `bir_cv_replay.py` thử tương thích ánh xạ lịch sử trong tiến trình đánh giá riêng, chỉ khi identity/hash corpus và group không đổi; phải khớp toàn bộ manifest và audit, không nới kiểm tra leakage/coverage. Ghi phiên bản và chế độ split vào log/báo cáo.
- `bir_cv_explanation.py` phân rã điểm hạng 1 và điểm quyết định bằng SHAP của CatBoost hoặc đóng góp logit cộng tính của Logistic Regression (kể cả từng gate riêng). Bốn nhóm URL, HTML, OCR (gồm OCR và đặc trưng hình ảnh), Truy hồi & đối chiếu (ranking/đồng thuận/quan hệ BKB và tín hiệu hỗn hợp). Tỷ trọng là độ lớn đóng góp ròng từng nhóm chia tổng độ lớn, kèm dấu; không phải xác suất. Kiểm tra tổng đóng góp + điểm gốc khớp điểm thô, calibration/ngưỡng khớp quyết định. Không có ứng viên thì báo rõ, không tạo tỷ lệ giả.
- Chỉ ghi `output/bir_outer_test_explained.json` nguyên tử sau khi đủ 1.613 dự đoán outer-test và kiểm tra toàn bộ provenance/điểm/coverage. UI đọc báo cáo mới hợp lệ, giữ dữ liệu lịch sử riêng; sai báo cáo phải báo lỗi. Các mẫu bị loại vẫn hiện Không rõ. Không chạy lại ReviewSamples. Đây là lần tái đánh giá nội bộ trên tập phát triển, dùng tham chiếu DINOv2 float16 đã lưu nên số liệu có thể khác gốc; không phải blind test hoặc chứng cứ checkpoint cuối. Thiếu media, encoder, sai split hoặc sai dữ liệu phải dừng. Windows/full replay/holdout độc lập chưa xác minh.

## BIR Text-only Ranking và dashboard đối chiếu (2026-11-24)

- Profile `ReviewEvaluation` hiện chỉ huấn luyện CatBoost Ranker, truy xuất BM25/RRF từ BKB đóng băng, dùng URL, HTML, chữ OCR (Tesseract) và đặc trưng tổng hợp từ text. Không dùng DINOv2, embedding ảnh, logo similarity, classifier Decision hoặc ngưỡng Open-set. Screenshot chỉ phục vụ OCR và hiển thị. Giữ nguyên `models/bir/`, gói `models/bir_text/` nếu đã tồn tại, ZIP huấn luyện, baseline outer-test và `Input_BIR`.
- `bir_text_training.py` kiểm tra OCR trên một mẫu thật, corpus, admission và 5 outer folds theo manifest gốc. Kiểm tra audit inner fold chỉ để xác minh provenance của split lịch sử, không fit/chọn tham số inner fold. Dùng `TextBuilder` chung cho train/inference, không đưa nhãn thật vào đặc trưng. Tái sử dụng cache `output/bir_text_ocr.sqlite3` theo hash raster và phiên bản/cấu hình OCR. Thiếu đặc trưng phải dừng trước fit. Không crawl/tải encoder.
- Recipe cố định: PairLogit, 200 iterations, depth 5, seed 42. Mỗi outer fold chỉ fit một ranker trên outer-train Có BKB có ID ánh xạ; dự đoán outer-test tách group. Đưa đủ 1.613 mẫu qua Ranking, lưu Top 5 và SHAP của ứng viên hạng nhất; 1.000 mẫu Có BKB có ID dùng để tính Top 1/Top 5/MRR@5, 588 ngoài BKB và 25 chưa ánh xạ ID không chấm ranking; 351 mẫu bị loại theo protocol lịch sử vẫn hiển thị. Không ứng viên thì không tạo điểm/SHAP. SHAP có dấu theo URL, HTML, OCR (chỉ chữ), Truy hồi & đối chiếu (nhóm `combined`: truy hồi, so sánh tên, đồng thuận nguồn và quan hệ BKB); tỷ trọng là độ lớn đóng góp ròng theo nhóm, không phải xác suất.
- Chỉ sau khi đủ outer-test và validate mới fit ranker cuối trên tập phát triển có ID ánh xạ và publish nguyên tử `models/bir_text_ranker/{ranker.cbm,evaluation.json,manifest.json}`. Không ghi đè model gốc/phiên bản trước. `ReviewUI`/GET chỉ đọc báo cáo đã lưu; so baseline lịch sử cùng cohort/split bằng Top 1, Top 5, MRR@5; coverage ứng viên, mẫu số và giới hạn đánh giá nằm trong màn con So sánh & phạm vi. Màn chính chỉ ba KPI, Top 5, biểu đồ SHAP và bảng thông tin thiết yếu. Cả hai tab Text-only dùng `ui/ranking_details.py` chuẩn hóa Softmax có dịch theo điểm lớn nhất trên tối đa năm ứng viên đang hiển thị; chỉ hiển thị tỷ trọng (%) và mở hộp thoại xem điểm Ranking gốc. Không chuẩn hóa thiếu điểm, không diễn giải là xác suất, không đổi thứ tự hoặc dữ liệu lưu; BIR gốc giữ điểm lịch sử. Cả Nhận diện thực tế và Đánh giá BIR hiển thị tỷ trọng SHAP ròng có dấu (%) theo nhóm cho đúng ứng viên Top 1; độ dài thanh là trị tuyệt đối tỷ trọng, không phải xác suất. Tổng độ lớn bằng 100% nếu mẫu số khác 0; tất cả nhóm bằng 0 thì hiện dấu gạch ngang. Bấm thanh tín hiệu mở bảng tên đặc trưng tiếng Việt, tỷ trọng có dấu trong nhóm (chia tổng độ lớn SHAP từng đặc trưng trong nhóm), SHAP gốc, tổng SHAP nhóm và bằng chứng thực nếu có; mã feature trong tooltip. Chỉ hiện cột đầu vào khi được lưu, nếu thiếu chỉ báo ngắn; không lặp công thức hoặc diễn giải dài. Báo cáo Ranking hiện có chỉ lưu SHAP từng feature và nguồn hỗ trợ; không suy ngược vector hay đoạn văn bản. Kết quả suy luận mới lưu thêm vector hạng 1 và trích đoạn khớp tên từ văn bản URL/HTML/OCR (tối đa 240 ký tự mỗi nguồn, không đưa vào feature hoặc hash vector); hiển thị dạng văn bản đã escape. Không tự tính lại mẫu cũ, không sửa báo cáo đã ghim. Không dùng Accuracy Có/Không, Precision, Recall, F1 hoặc ma trận Decision làm thước đo model ranking mới. Không phải blind test hoặc ablation kiểm soát một biến.
- `ui/reviews.py` tách khung live thành Nhận diện bằng BIR (Top 5, SHAP, trạng thái hỗ trợ hạng 1), Nhận diện bằng tra cứu độc lập (gợi ý nguồn, QID/P856, trạng thái), và Kết luận BKB lấy nguyên phân loại backend. Không hiện mục tra cứu khi không cần chạy; không suy danh tính từ tên hiển thị website. Bằng chứng HTML/OCR, mô tả và điểm thô xem qua hộp thoại thông tin hiện có; giữ biểu đồ thời gian, cột duyệt và kiểm tra backend. Các màn lưu mẫu/đánh giá giữ hành vi cũ.
- Màn `Nhận diện thực tế` trình bày riêng ứng viên Wikidata của lượt tra cứu vừa thực hiện, QID, P856 khớp đường dẫn website và tình trạng QID trong BKB. Kết quả Brave khớp hostname (nếu có) chỉ là gợi ý chưa xác minh, không tự đổi nhãn BKB. Kết quả Wikidata đủ điều kiện được đối chiếu riêng theo chính sách bên dưới; không sửa điểm Ranking.
- `BirWebsiteRecognizer` dùng gói Ranking hợp lệ khi đã có, trước đó dùng BIR gốc; gói mới sai hash thì dừng, không fallback. Điểm ranker chỉ để xếp hạng, không xác suất chấp nhận. Nhãn Có của nghiệp vụ có thể dựa vào hạng 1 trùng ứng viên duy nhất của BKB precheck không bị cắt. Khi không khớp, `live_review.py` đối chiếu kết quả tra cứu hoàn chỉnh: chỉ một QID có tên phù hợp và P856 trực tiếp, kiểm tra QID thật trong snapshot, tên và precheck không xung đột. Nếu QID có trong BKB thì Có, nếu QID ngoài BKB và đủ hồ sơ HTML/hash/screenshot/OCR thì Không có; các nhánh thiếu/mơ hồ/lỗi giữ Không rõ. `recognition.py` lưu trích đoạn OCR giới hạn; `live_review.py` giữ title/h1 và trích đoạn OCR cùng bằng chứng tra cứu. `review_queue.py` chỉ tạo hồ sơ khi được yêu cầu, lưu logo/screenshot qua asset store và kiểm tra lại snapshot/QID/tên/ảnh trước duyệt; `bkb_handoff.py` kiểm tra lại trước xuất nháp. Không thay quy tắc NO_CANDIDATES/BIR gốc. Không tự xác minh danh tính, ghi hàng chờ hoặc BKB. Full training và Windows cần nghiệm thu riêng.
