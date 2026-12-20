---
name: video-tin-hot
description: Làm VIDEO bản tin ngắn 9:16 kèm giọng đọc AI (edge-tts) từ các tin nóng nhất trong 24h qua (không cần đủ 12 tin, tự rút vừa ≤ 59s) để đăng TikTok, Facebook Reels và YouTube Shorts. Dùng khi người dùng nói "làm video tin hot", "video bản tin", "đăng video tiktok", "video giọng đọc", "xuất reels/shorts".
---

# Skill: Video tin hot (giọng đọc AI `edge-tts`)

Chuyên tạo **1 video dọc 9:16 (`1080×1920`, ≤ 59s, không nhúng nhạc bản quyền)** chỉ gồm **các tin nóng nhất (thường 3–5 tin, không cần đủ 12 tin)** có giọng đọc dẫn chuyện tự nhiên bằng `edge-tts` — dùng đăng thẳng **TikTok, Facebook Reels và YouTube Shorts**.

## 1. Phong cách kịch bản giọng đọc (ĐÃ CHỐT)
- **KHÔNG đọc tiêu đề/teaser dài dòng của ảnh bìa đầu tiên.**
- **Câu mở đầu (trên ảnh bìa):**
  - Mặc định script tự đọc: `"Mời các bạn đến với bản tin Quy Nhơn 24 giờ qua trong <buổi> nay như sau."` *(tự khớp `sang` → sáng nay, `trua` → trưa nay, `chieu` → chiều nay, `toi` → tối nay)*.
  - Có thể ghi đè trực tiếp trong JSON bằng trường `"tts_intro"`.
- **Thân bài (chỉ chọn 3–5 tin nóng nhất):**
  - Script tự đánh số tự nhiên: **`"Tin 1. ..."` → `"Tin 2. ..."` → `"Tin 3. ..."` → `"Tin 4. ..."`**.
  - Ưu tiên tin: *An ninh/pháp luật gây chú ý · CSGT phạt nóng · Quy hoạch/hạ tầng Quy Nhơn · Chính sách sát sườn người dân*. **Cắt sạch** tin hội họp, lễ tân, học đường nhẹ nhàng.
  - Viết mỗi tin ngắn gọn **80–160 ký tự** để đọc nhanh, rõ, lọt gọn **≤ 59 giây**.
- **Câu kết (trên ảnh outro):**
  - Mặc định script tự đọc: `"Mời các bạn vào kênh để đọc tin tức nhiều hơn."` (kéo người xem bấm vào trang cá nhân đọc bản đầy đủ 12 tin dạng ảnh lướt!).
  - Có thể ghi đè trực tiếp trong JSON bằng trường `"tts_outro"`.

## 2. Quy trình thực hiện (làm đúng thứ tự)
1. **Dùng lại bản tin mới nhất** trong `skills/ban-tin/inbox/YYYYMMDD-quy-nhon-<buoi>.json` (nếu trong ngày chưa có thì chạy `ban_tin.py scan --date YYYY-MM-DD`, chọn **4–5 tin nóng nhất** rồi lưu file JSON mới với `"session": "sang" | "trua" | "chieu" | "toi"`).
2. **Nếu bản JSON có 12 tin:** không cần tạo file mới nếu thứ tự **4 tin đầu đã là 4 tin nóng nhất** — chỉ cần thêm cờ `--max-video-items 5` (script tự rút gọn còn vừa ≤ 59s). Nếu muốn chọn đích danh các tin nóng nằm rải rác, tạo file JSON riêng `skills/ban-tin/inbox/YYYYMMDD-quy-nhon-<buoi>-hot.json` chỉ gồm **4–5 tin hot đó**.
3. **Chạy lệnh render video giọng đọc:**
   ```powershell
   # Chỉ xuất video tin hot (1 file MP4 ≤ 59s kèm giọng đọc AI):
   py -X utf8 F:\QuyNhon24h_Tiktok\skills\ban-tin\scripts\ban_tin.py render skills\ban-tin\inbox\<file>.json --mode video --voice vi-VN-NamMinhNeural --rate "+20%" --max-video-items 5 --max-seconds 59

   # Hoặc xuất CẢ bộ ảnh 14 tấm + video tin hot cùng lúc:
   py -X utf8 F:\QuyNhon24h_Tiktok\skills\ban-tin\scripts\ban_tin.py render skills\ban-tin\inbox\<file>.json --mode ca-hai --voice vi-VN-NamMinhNeural --rate "+20%" --max-video-items 5 --max-seconds 59
   ```
   - Đổi sang giọng nữ: `--voice vi-VN-HoaiMyNeural`.
   - Muốn video dài hơn (chỉ đăng TikTok / FB Reels, không đăng YT Shorts): tăng `--max-seconds 85`.
4. **Kiểm tra thành phẩm:**
   - Video xuất ra tại `data/output/<ten>-video/<ten>_<HHhMM>-reels-shorts.mp4` (hoặc `-anh/` nếu dùng `--mode ca-hai`).
   - Đảm bảo **không nhúng nhạc bản quyền** (lúc đăng trên TikTok/Reels/Shorts tự chọn thêm nhạc nền nhỏ ~10–15% trong app nếu muốn).
5. **Báo lại người dùng:** đường dẫn `.mp4`, thời lượng, danh sách các tin đã đọc theo thứ tự `Tin 1, 2, 3...`, caption + đủ **6 hashtag** `#quynhon #tinquynhon #gialai #binhdinh #tintuc #quynhon24hqua` và câu `pin_comment` kéo người xem vào trang cá nhân đọc bản đầy đủ 12 tin.

## 3. Quy tắc an toàn bắt buộc
- Không bịa số liệu; luôn trích nguồn báo chính thống; viết tắt tên cá nhân trong tin án hình sự/tai nạn theo `skills/ban-tin/reference/tiktok-terms-compliance.md`.
- **Không tự bấm Đăng / Post** khi đẩy lên TikTok Studio — để người dùng tự chọn nhạc nền nhỏ và tự bấm Đăng.
