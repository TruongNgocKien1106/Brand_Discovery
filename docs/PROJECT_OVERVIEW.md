# Tổng quan Brand_Discovery

**Giai đoạn:** triển khai theo lát cắt; các chức năng chưa được kiểm chứng thực tế trên Windows không được coi là hoàn thành.

## Goal đã duyệt

Hệ thống nhận URL một trang web, kết hợp kết quả từ BIR và Logo Model khi khả dụng, kiểm tra BKB, chỉ khám phá thương hiệu mới khi cần và xác minh từ nguồn độc lập trước khi chuyển hồ sơ cho Auto BKB Update của người 2. Người vận hành ưu tiên mức tự động hóa cao nhưng không chấp nhận thêm sai thương hiệu.

## Những quyết định đã chốt

- BIR Review (3) là baseline bất biến. BIR Text-only mới chỉ xử lý văn bản URL, HTML và OCR, không dùng đặc trưng ảnh; chỉ huấn luyện một CatBoost Ranker mới, giữ riêng checkpoint và báo cáo so sánh; không huấn luyện Open-set Decision. Logo Model của cộng tác viên sẽ tích hợp sau.
- `MATCHED`, `AMBIGUOUS`, `UNKNOWN` là trạng thái nhận diện; `UNAVAILABLE` là tình trạng kỹ thuật của adapter.
- Khi bất đồng hoặc chưa chắc chắn, chạy BKB Pre-check đa tín hiệu: `EXISTING`, `POSSIBLE_EXISTING`, `NOT_FOUND`.
- Không so trực tiếp điểm confidence khác model. Khi hai model bất đồng, giữ `AMBIGUOUS` rồi Verification-only nếu brand đã có, hoặc Discovery nếu chưa có.
- Khi xác minh độc lập giải quyết được bất đồng brand cũ, được chuyển `MATCHED` và lưu lịch sử. Đối với brand mới chưa có BKB, giữ `UNKNOWN`/`AMBIGUOUS` và chỉ xuất `READY_FOR_STAGING` sau khi đủ bằng chứng.
- Chỉ chủ động phát hiện brand mới, không crawl làm giàu brand cũ. Pre-check tự đồng bộ các snapshot **đã kích hoạt** và an toàn, không tự chấp nhận gộp/xóa/đổi Brand ID.
- Discovery dùng Wikidata + Search API chưa chọn nhà cung cấp + targeted crawl có hạn mức. Kiểm chứng nguồn phân tầng; logo không bắt buộc nếu danh tính đủ bằng chứng.
- Handoff là JSON + logo được phép lưu + bằng chứng + SHA-256, độc lập với cách truyền. Người 2 cấp Brand ID, staging, activation và rollback.
- Dataset `Input_BIR` đóng băng, read-only; không ghi đè model gốc hoặc chỉnh benchmark. Người dùng đã duyệt huấn luyện model Text-only riêng, giữ nguyên 5 outer folds theo group và giải thích từng outer-test; công thức cố định, không fit inner fold hay Decision, không đưa mẫu outer-test vào fit/chọn tham số của fold, không gọi checkpoint refit cuối làm model test. Sau đánh giá hợp lệ, model mới là ứng viên BIR nghiên cứu cho nhận diện thực tế; không có quyền xác minh hoặc ghi BKB.

## MVP kiểm chứng độc lập

Nghiệm thu MVP qua mock receiver, không chờ Logo Model hoặc updater thật. KPI mục tiêu: Precision ≥98% với hồ sơ tự chấp nhận; Brand Recall (thương hiệu mới duy nhất) ≥70%, Website Recall báo riêng. Đánh giá có nhãn độc lập, báo khoảng tin cậy 95%; cỡ mẫu phương án A: ít nhất 100 brand mới duy nhất, 100 candidate tự chấp nhận, 50 trường hợp đối chứng. Đây là mục tiêu tương lai, **chưa có kết quả đo**.

## Lát cắt code hiện tại

Input sản phẩm: một URL HTTPS công khai. Khi tìm thấy tên/hostname trùng BKB, chỉ trả `POSSIBLE_EXISTING` cùng Brand ID ứng viên (không tự xác nhận domain). Khi `NOT_FOUND`, thu thập hồ sơ ứng viên gồm tên/mô tả/ngành nghề và các liên kết/logo dưới dạng manh mối có provenance; website tự khai không thể xác minh độc lập. `link.txt` chỉ dùng để thử lần lượt các URL thực tế; một URL vẫn là đầu vào chính. Bổ sung đường chạy tùy chọn cho model ONNX cục bộ với đầu vào là logo tải an toàn; trọng số BIR/Logo và calibration chưa có trong context nên **chưa có chứng cứ inference thật trên Windows**. Nếu không chỉ định model, hệ thống tiếp tục báo `UNAVAILABLE`, không tải ảnh. Chưa tự kết luận brand mới, chưa dùng Wikidata/Search API, chưa đóng gói `READY_FOR_STAGING` hoặc sửa BKB.

**Cập nhật lát cắt nghiên cứu BIR:** Có thể nạp `.cbm` từ gói suy luận `models/bir/`
qua tùy chọn riêng và chạy ranker/decision bằng đầu vào HTML + logo. Vì
khác dữ liệu screenshot/OCR huấn luyện và thiếu encoder DINOv2 nguyên bản,
đây chỉ là gợi ý kỹ thuật, không đạt chuẩn nhận diện hay xác minh độc lập.

## Updated operator approval policy (2026-11-20)

The user explicitly requires a pending-review list rather than automatic BKB
insertion. `NOT_FOUND` is only an unverified observation; the new queue records
candidates for manual review. An operator may mark a candidate approved **for
further verification** or rejected, without changing its `identity_verified`
or `ready_for_staging` state. This supersedes any reading of the earlier
"auto-accepted candidate" KPI as permission to modify BKB. No stage, merge,
brand ID allocation or activation occurs in Brand_Discovery; future receiver
acceptance and an authenticated human authorization policy remain separate
unapproved integration decisions.

Bổ sung đã duyệt (25/11/2026): trong Nhận diện thực tế, bỏ thao tác tạo hồ sơ
trung gian. Người vận hành xem bằng chứng và quyết định trực tiếp; chỉ lưu hồ sơ
và quyết định khi bấm Duyệt/Từ chối hợp lệ. Không tự tạo hoặc xóa hồ sơ, không
bỏ xác minh tiếp, không ghi BKB; đường dẫn duyệt mẫu/hồ sơ cũ vẫn giữ.

## Bổ sung luồng xuất đề xuất BKB có xác nhận thủ công (20/11/2026)

Sau khi người vận hành duyệt một hồ sơ để **xác minh tiếp**, giao diện cục bộ
cho phép sửa tên, loại thực thể, tên khác, URL, QID, URL logo và ghi lý do;
chọn **đề xuất thương hiệu mới** hoặc **đề xuất liên kết thương hiệu đã có**.
Trước khi xuất hồ sơ, hệ thống hiển thị thay đổi dự kiến, cảnh báo trùng lặp
và kiểm tra checksum snapshot BKB. Người vận hành phải xác nhận riêng để xuất
một yêu cầu JSON **chưa xác minh** vào `output/bkb_change_requests/`.

Đây **không** phải thao tác thêm/cập nhật BKB. Bản đề xuất chưa được xác thực
quyền sở hữu domain, chưa được cấp Brand ID hoặc phép staging. Auto BKB Update
vẫn là hệ thống riêng cần hợp đồng tiếp nhận, xác thực người duyệt và cơ chế
kiểm tra/phiên bản hóa/kích hoạt. Trong khi chưa có source updater được xác
minh, chức năng Publish thật phải bị khóa. Mọi dữ liệu `Input_BIR` và model vẫn
chỉ đọc; không chạy xuất bản tự động từ lần quét URL.


## Review evidence hiển thị (20/11/2026)

Review UI phải cho người vận hành nhìn thấy ảnh logo/OG ứng viên, ảnh
screenshot HTML cô lập, tên và loại thực thể cùng nguồn trước khi ra quyết định.
Ảnh được lưu tạm trong `output/`, có SHA-256 và chỉ từ dữ liệu đã thu thập
an toàn; không biến logo/screenshot thành bằng chứng xác minh độc lập.
Các quyết định duyệt hoặc xuất gói nháp vẫn không sửa BKB.

## Dashboard vận hành (24/11/2026)

Hai chế độ: `Nhận diện thực tế` (nhập một URL HTTPS, chạy pipeline BIR/BKB
và xem kết quả) và `Danh sách mẫu` (1.000 URL chạy chung pipeline BIR/BKB
qua `ReviewSamples`, sau đó đọc kết quả đã lưu). Danh sách
mẫu dùng combobox Có / Không có / Không rõ, một danh sách bên trái và chi
tiết website bên phải. Ảnh logo/OG đủ lớn để xem, screenshot mở lớn khi bấm,
nhãn Có / Không có / Không rõ nhất quán ở bộ lọc và chi tiết BKB.
Loại thực thể chỉ là gợi ý từ nguồn; thiếu thông tin không tự phân loại. Mở dashboard không tự chạy BIR hoặc crawl lại.
Từ một kết quả đủ điều kiện, người vận hành mở màn con duyệt; không còn tab
Duyệt vào BKB. Duyệt có lý do và xuất nháp vẫn chưa xác minh độc lập, không
ghi BKB trực tiếp. Ba nhãn xác định sau dự đoán BIR và đối chiếu BKB:
Có khi BIR MATCHED và Brand ID có trong BKB, không mâu thuẫn; Không có
khi BIR UNKNOWN thật, tra cứu cần thiết hoàn tất, không có ứng viên; Không rõ
khi thiếu verdict, mơ hồ, mâu thuẫn hay lỗi. Mẫu metadata cũ phải nhận diện lại.

## Nhận diện và đề xuất thương hiệu ngoài BKB (25/11/2026)

Với BIR Text-only Ranking, kết quả xếp hạng không phải quyết định Có/Không có.
Khi hạng 1 không được BKB precheck xác nhận, tra cứu độc lập đủ điều kiện có
thể xác định ứng viên Có BKB hoặc đề xuất ứng viên chưa có BKB. Nếu QID/P856
duy nhất phù hợp, không xung đột và đủ hồ sơ HTML, OCR, screenshot, logo nếu
tải được, người vận hành được mở màn duyệt; thiếu bằng chứng giữ Không rõ.
Vẫn chỉ duyệt/xuất đề xuất chưa xác minh, không tự ghi BKB, không phục hồi
Open-set hoặc train lại model.
