import html
import os
import re
import time
import threading
from io import BytesIO
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, urljoin

import requests
import cloudscraper
from bs4 import BeautifulSoup
from ebooklib import epub
from PIL import Image, ImageOps
from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

# ============================================================
# WEB SERVER CHO RENDER
# ============================================================
class SimpleHTTPRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write("Bot TruyenFull & Multi-Site đang hoạt động!".encode('utf-8'))

    def do_HEAD(self):
        self.send_response(200)
        self.send_header('Content-type', 'text/html; charset=utf-8')
        self.end_headers()

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(('0.0.0.0', port), SimpleHTTPRequestHandler)
    server.serve_forever()


# ============================================================
# CẤU HÌNH BOT & CHỐNG TƯỜNG LỬA (CLOUDSCRAPER)
# ============================================================
BOT_TOKEN = os.getenv("BOT_TOKEN_TRUYENFULL") or os.getenv("BOT_TOKEN")

scraper = cloudscraper.create_scraper(
    browser={
        'browser': 'chrome',
        'platform': 'windows',
        'desktop': True
    }
)


def log(msg: str):
    print(msg, flush=True)


def get_soup(url: str):
    try:
        response = scraper.get(url, timeout=35)
        if response.status_code == 200:
            return BeautifulSoup(response.text, "lxml")
        log(f"⚠️ Status {response.status_code} khi tải {url}")
    except Exception as e:
        log(f"❌ Lỗi tải {url}: {e}")
    return None


def clean_chapter_html(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html, "html.parser")

    for tag in soup.find_all([
        "script", "style", "iframe", "ins", "button",
        "form", "noscript", "svg", "canvas", "img", "a"
    ]):
        tag.decompose()

    for tag in soup.find_all(["div", "span", "font", "table", "pre", "blockquote", "center"]):
        tag.unwrap()

    for tag in soup.find_all(True):
        tag.attrs = {}

    text_or_html = str(soup)
    # Xóa ký tự điều khiển không hợp lệ trong XML 1.0
    text_or_html = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text_or_html)
    unescaped = html.unescape(text_or_html).strip()
    if not unescaped:
        return ""

    # Nếu chưa có thẻ <p>, tách dòng và bọc từng đoạn bằng <p>
    if "<p>" not in unescaped.lower():
        lines = [ln.strip() for ln in re.split(r"<br\s*/?>|\n+", unescaped) if ln.strip()]
        return "".join(f"<p>{html.escape(ln)}</p>" for ln in lines)

    return unescaped


def download_chapter(url: str):
    soup = get_soup(url)
    if not soup:
        return None

    content = (
        soup.select_one(".chapter-content")
        or soup.select_one("#chapter-c")
        or soup.select_one(".chapter-c")
        or soup.select_one(".entry-content")
        or soup.select_one(".post-content")
    )
    if not content:
        return None

    for tag in content.find_all(["script", "style", "div", "ins", "iframe", "button"]):
        tag.decompose()

    cleaned = clean_chapter_html(str(content))
    return cleaned if cleaned else None


def extract_author(soup: BeautifulSoup) -> str:
    author_el = (
        soup.select_one("[itemprop='author']")
        or soup.select_one(".author a")
        or soup.select_one(".author")
        or soup.select_one(".truyen-author a")
        or soup.select_one(".truyen-author")
    )
    if author_el:
        text = author_el.get_text(" ", strip=True)
        text = re.sub(r'^(Tác giả|Author)\s*[:：]\s*', '', text, flags=re.IGNORECASE).strip()
        if text:
            return text
    return "Không rõ tác giả"


def extract_cover_url(soup: BeautifulSoup) -> str | None:
    img_tag = (
        soup.select_one(".book img")
        or soup.select_one(".truyen-info img")
        or soup.select_one(".info img")
        or soup.select_one("div.book img")
        or soup.select_one(".img-responsive")
        or soup.select_one("img[itemprop='image']")
    )

    if img_tag:
        for attr in ("data-src", "data-lazy-src", "data-original", "src", "srcset"):
            val = img_tag.get(attr)
            if val and val.strip():
                return val.strip().split()[0] if attr == "srcset" else val.strip()

    info_section = soup.select_one(".col-info, .truyen-info, .book-info")
    if info_section:
        first_img = info_section.select_one("img")
        if first_img:
            for attr in ("data-src", "data-lazy-src", "data-original", "src"):
                val = first_img.get(attr)
                if val and val.strip():
                    return val.strip()

    meta_img = (
        soup.select_one("meta[property='og:image']")
        or soup.select_one("meta[name='twitter:image']")
        or soup.select_one("link[rel='image_src']")
    )
    if meta_img:
        val = meta_img.get("content") or meta_img.get("href")
        if val and val.strip():
            return val.strip()

    return None


def fetch_cover_bytes(cover_url: str, referer_url: str):
    try:
        resp = scraper.get(cover_url, headers={"Referer": referer_url}, timeout=20)
        ctype = resp.headers.get("Content-Type", "").lower()
        if (
            resp.status_code == 200
            and len(resp.content) > 500
            and b"<html" not in resp.content[:200].lower()
            and ("image/" in ctype or not ctype)
        ):
            return resp.content, ctype
        log(f"⚠️ Scraper tải ảnh chưa đạt | status={resp.status_code} | type={ctype} | size={len(resp.content)}")
    except Exception as e:
        log(f"⚠️ Scraper lỗi khi tải ảnh: {e}")

    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            "Referer": referer_url,
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        }
        resp = requests.get(cover_url, headers=headers, timeout=20)
        ctype = resp.headers.get("Content-Type", "").lower()
        if (
            resp.status_code == 200
            and len(resp.content) > 500
            and b"<html" not in resp.content[:200].lower()
            and ("image/" in ctype or not ctype)
        ):
            return resp.content, ctype
        log(f"⚠️ Requests tải ảnh thất bại | status={resp.status_code} | type={ctype} | size={len(resp.content)}")
    except Exception as e:
        log(f"⚠️ Requests lỗi khi tải ảnh: {e}")

    return None, ""


def convert_cover_to_jpeg(image_bytes: bytes):
    """
    Chuyển ảnh bìa bất kể định dạng đầu vào (WebP/PNG/JPEG...) thành JPEG.
    Nền trắng được dùng cho ảnh có vùng trong suốt để tránh nền đen trên Kindle.
    """
    try:
        with Image.open(BytesIO(image_bytes)) as source:
            image = ImageOps.exif_transpose(source)
            image.load()

            # JPEG không hỗ trợ alpha; ghép ảnh trong suốt lên nền trắng.
            if image.mode in ("RGBA", "LA") or (
                image.mode == "P" and "transparency" in image.info
            ):
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")

            output = BytesIO()
            image.save(output, format="JPEG", quality=90, optimize=True)
            jpeg_bytes = output.getvalue()

            if not jpeg_bytes:
                raise ValueError("Ảnh JPEG sau chuyển đổi bị rỗng")

            return jpeg_bytes
    except Exception as e:
        log(f"❌ Không thể chuyển ảnh bìa sang JPEG: {e}")
        return None


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    urls = re.findall(r"https?://[^\s]+", update.message.text)
    if not urls:
        return

    status = await update.message.reply_text("⏳ Đang kết nối và quét danh sách chương chuẩn xác...")

    story_url = urls[0].strip().rstrip(".,!?)")
    log(f"▶️ Bắt đầu xử lý link: {story_url}")

    main_soup = get_soup(story_url)
    if not main_soup:
        await status.edit_text("❌ Không thể kết nối tới trang truyện. Web có thể đang chặn hoặc sai link.")
        return

    title_el = (
        main_soup.select_one("h1")
        or main_soup.select_one(".title")
        or main_soup.select_one(".truyen-title")
        or main_soup.select_one("[itemprop='name']")
    )
    if title_el:
        title = title_el.get_text().strip()
    else:
        page_title = main_soup.select_one("title")
        title = page_title.get_text().strip() if page_title else "Truyện"

    if "|" in title:
        title = title.split('|')[0].strip()
    title = re.sub(r'\s*-\s*(Truyện.*|Đọc.*)$', '', title, flags=re.IGNORECASE).strip()
    if not title:
        title = "Truyện Không Tên"

    author = extract_author(main_soup)
    raw_cover_url = extract_cover_url(main_soup)
    full_cover_url = urljoin(story_url, raw_cover_url) if raw_cover_url else None
    log(f"🖼️ DEBUG Cover URL: {full_cover_url} | Tác giả: {author}")

    parsed_url = urlparse(story_url)
    base_domain = f"{parsed_url.scheme}://{parsed_url.netloc}"
    story_path = parsed_url.path.rstrip('/')

    links = []
    current_page_url = story_url
    page_num = 1
    visited_pages = set()

    while current_page_url and current_page_url not in visited_pages:
        visited_pages.add(current_page_url)
        soup = main_soup if current_page_url == story_url else get_soup(current_page_url)
        if not soup:
            break

        chapter_tags = soup.select("#list-chapter a, .list-chapter a, .chapter-list a, .zaraz-list a")
        if not chapter_tags:
            break

        new_chapters_in_page = 0
        for a in chapter_tags:
            href = a.get('href', '')
            if href:
                full_url = href if href.startswith("http") else urljoin(base_domain, href)
                if story_path not in full_url:
                    continue
                text = a.get_text().strip()
                if text and not any(l['url'] == full_url for l in links):
                    links.append({"name": text, "url": full_url})
                    new_chapters_in_page += 1

        if new_chapters_in_page == 0:
            break

        pagination_links = soup.select(".pagination a, .pages a")
        next_url = None
        for p_link in pagination_links:
            text_p = p_link.get_text().strip()
            if "Trang sau" in text_p or ">" in text_p or str(page_num + 1) == text_p:
                next_url = p_link.get('href')
                break

        if next_url:
            next_full_url = next_url if next_url.startswith("http") else urljoin(base_domain, next_url)
            if next_full_url == current_page_url:
                break
            current_page_url = next_full_url
            page_num += 1
        else:
            if page_num < 40:
                if story_url.endswith("/"):
                    guessed_url = f"{story_url}trang-{page_num + 1}/"
                else:
                    guessed_url = f"{story_url}/trang-{page_num + 1}/"
                current_page_url = guessed_url
                page_num += 1
            else:
                break
        time.sleep(0.3)

    if not links:
        await status.edit_text("❌ Không tìm thấy chương nào hoặc link không hợp lệ.")
        return

    await status.edit_text(f"📚 {title}\n✅ Quét thành công {len(links)} chương chuẩn xác. Đang tải nội dung...")

    book = epub.EpubBook()
    book.set_identifier('truyen_' + re.sub(r'\W+', '', title))
    book.set_title(title)
    book.set_language('vi')
    book.add_author(author)

    has_cover = False
    if full_cover_url:
        img_bytes, ctype = fetch_cover_bytes(full_cover_url, story_url)
        if img_bytes:
            jpeg_bytes = convert_cover_to_jpeg(img_bytes)
            if jpeg_bytes:
                try:
                    # Luôn nhúng ảnh bìa JPEG để tương thích Send to Kindle.
                    book.set_cover("cover.jpg", jpeg_bytes)
                    has_cover = True
                    log(
                        f"✅ Đã chuyển và gắn ảnh bìa JPEG thành công "
                        f"({len(img_bytes)} bytes đầu vào, {len(jpeg_bytes)} bytes JPEG)"
                    )
                except Exception as e:
                    log(f"❌ Lỗi khi set_cover: {e}")

    chapters_list = []
    success_count = 0

    for i, item in enumerate(links):
        body_html = download_chapter(item['url'])
        if body_html:
            chap = epub.EpubHtml(
                title=item['name'],
                file_name=f"chap_{i+1}.xhtml",
                lang="vi"
            )
            chap.content = f"<h2>{html.escape(item['name'])}</h2>{body_html}"
            book.add_item(chap)
            chapters_list.append(chap)
            success_count += 1

        if i % 15 == 0 or i == len(links) - 1:
            pct = int(((i + 1) / len(links)) * 100)
            try:
                await status.edit_text(f"📚 {title}\n⏳ Đang tải: {pct}%\n({i+1}/{len(links)})")
            except Exception:
                pass
        time.sleep(0.2)

    if success_count == 0:
        await status.edit_text("❌ Tải thất bại do trang web chặn toàn bộ nội dung.")
        return

    book.toc = tuple(chapters_list)
    book.spine = ['nav'] + chapters_list

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    safe_title = re.sub(r'[\\/*?:"<>|]', "", title).strip() or "Truyen"
    file_name = f"{safe_title}.epub"
    epub.write_epub(file_name, book)

    cover_status = "Ảnh bìa JPEG & Mục lục đầy đủ!" if has_cover else "Mục lục đầy đủ (không lấy được ảnh bìa)"

    await status.edit_text("⬆️ Đang gửi file EPUB qua Telegram...")
    try:
        with open(file_name, "rb") as f:
            await update.message.reply_document(
                document=f,
                caption=f"✅ Xong: {title}\n✍️ Tác giả: {author}\n📖 {success_count}/{len(links)} chương chuẩn xác + {cover_status}"
            )
    finally:
        await status.delete()
        if os.path.exists(file_name):
            os.remove(file_name)


def main():
    threading.Thread(target=run_web_server, daemon=True).start()

    if not BOT_TOKEN:
        log("❌ Thiếu BOT_TOKEN!")
        return

    log("🚀 Bot đang khởi động polling...")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
