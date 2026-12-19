# Nhật ký quyết định thiết kế Brand_Discovery

**Các quyết định chính đã được người dùng duyệt trong hội thoại.** Không cần hỏi lại Goal và các lựa chọn đã chốt để làm lát cắt đầu.

- Nhận diện nhiều model chạy song song; Logo Model sẽ bổ sung sau, có thể dùng ảnh logo trực tiếp hoặc crop bbox có sẵn.
- Bất đồng/không chắc chắn → BKB Pre-check đa tín hiệu → Verification-only hoặc Discovery.
- Discovery tìm kiếm có mục tiêu bằng Wikidata, Search API, crawl có hạn mức. Chưa chọn nhà cung cấp Search API.
- Xác minh phân tầng theo chất lượng, độc lập và tính nhất quán; bảo toàn bằng chứng của từng trường.
- Hồ sơ đủ điều kiện: JSON, logo gốc được phép lưu, SHA-256, provenance; không tự cấp Brand ID.
- Brand mới chưa có BKB: chưa trả MATCHED; thương hiệu cũ có bất đồng: chỉ xác minh danh tính, không làm giàu BKB.
- Tự đồng bộ Pre-check từ snapshot đã kích hoạt nếu thay đổi an toàn; không gộp/xóa/đổi ID.
- MVP của Người 1 nghiệm thu riêng bằng mock receiver, Precision/Brand Recall có nhãn chuẩn độc lập.
- Bộ nghiệm thu phương án A: ít nhất 100 brand mới, 100 candidate tự chấp nhận, 50 trường hợp đối chứng; báo 95% CI.

## Phần chưa triển khai

- Inference parity của BIR Review (3), Logo Model adapter thật và bbox detector.
- Quy tắc điểm/ngưỡng sau khi có đủ hai model và đánh giá độc lập.
- Nguồn truy vấn Wikidata, Search API, independent verification, thu thập ảnh gốc được phép lưu, gói handoff và receiver thật.
- Thực nghiệm live URL từ Windows, thời gian/crawl budget end-to-end và đánh giá KPI độc lập.

**Bước kế tiếp sau patch:** xác minh tại máy Windows với URL do người dùng chủ động chọn; sửa lỗi thật rồi mới nâng cấp nguồn Discovery/Verification. Không sửa BKB gốc.
