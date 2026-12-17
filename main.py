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
from telegram.ext import (
    Application,
    ContextTypes,
    MessageHandler,
    filters,
)

# ============================================================
# WEB SERVER CHO RENDER
# ============================================================

class SimpleHTTPRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = "Bot TruyenFull & Multi-Site đang hoạt động!".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        body = b""
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), SimpleHTTPRequestHandler)
    log(f"🌐 Web server đang chạy tại port {port}")
    server.serve_forever()


# ============================================================
# CẤU HÌNH BOT & SCRAPER
# ============================================================

BOT_TOKEN = (
    os.getenv("BOT_TOKEN_TRUYENFULL")
    or os.getenv("BOT_TOKEN")
)

scraper = cloudscraper.create_scraper(
    browser={
        "browser": "chrome",
        "platform": "windows",
        "desktop": True,
    }
)

REQUEST_TIMEOUT = 35
CHAPTER_DELAY = 0.2
PAGE_DELAY = 0.3
MAX_STORY_PAGES = 40

EPUB_CSS = """
@charset "UTF-8";

html {
    -webkit-text-size-adjust: 100%;
}

body {
    font-family: serif;
    line-height: 1.6;
    margin: 5%;
    padding: 0;
    text-align: justify;
}

h1, h2, h3 {
    font-family: serif;
    font-weight: bold;
    text-align: center;
    margin: 1.5em 0;
    page-break-after: avoid;
}

p {
    text-indent: 1.5em;
    margin: 0 0 0.8em 0;
    padding: 0;
}

a {
    color: inherit;
    text-decoration: none;
}
"""


def log(msg: str):
    print(msg, flush=True)


def get_soup(url: str):
    try:
        response = scraper.get(url, timeout=REQUEST_TIMEOUT)
        if response.status_code == 200:
            # requests/cloudscraper thường tự suy đoán encoding.
            response.encoding = response.apparent_encoding or response.encoding
            return BeautifulSoup(response.text, "lxml")

        log(f"⚠️ Status {response.status_code} khi tải {url}")

    except Exception as e:
        log(f"❌ Lỗi tải {url}: {e}")

    return None


# ============================================================
# LÀM SẠCH NỘI DUNG CHƯƠNG
# Chuyển nội dung về các đoạn văn bản đơn giản, tránh HTML lạ.
# ============================================================

def remove_invalid_xml_chars(text: str) -> str:
    return re.sub(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]",
        "",
        text,
    )


def clean_chapter_html(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html or "", "html.parser")

    # Xóa các thành phần không phải nội dung truyện.
    for tag in soup.find_all([
        "script", "style", "iframe", "ins", "button",
        "form", "noscript", "svg", "canvas", "img",
        "video", "audio", "input", "select", "textarea",
        "nav", "header", "footer",
    ]):
        tag.decompose()

    # Xóa các khối quảng cáo/chia sẻ thường gặp.
    for tag in list(soup.find_all(True)):
        classes = " ".join(tag.get("class", []))
        tag_id = str(tag.get("id", ""))
        marker = f"{classes} {tag_id}"

        if re.search(
            r"(^|[\s_-])(ads?|advert|banner|comment|comments|"
            r"social|share|related|recommend)([\s_-]|$)",
            marker,
            re.IGNORECASE,
        ):
            tag.decompose()

    paragraphs = []

    # Trường hợp trang có sẵn các thẻ p: lấy nội dung từng đoạn.
    p_tags = soup.find_all("p")

    if p_tags:
        for p in p_tags:
            # Dùng dấu cách để tránh chữ bị dính khi HTML chia inline.
            text = p.get_text(" ", strip=True)
            text = re.sub(r"\s+", " ", text).strip()
            text = remove_invalid_xml_chars(text)

            if text:
                paragraphs.append(text)

    else:
        # Trường hợp trang dùng <br> hoặc các khối div thay cho <p>.
        for br in soup.find_all("br"):
            br.replace_with("\n")

        # Tách theo dòng; nếu trang không có xuống dòng, vẫn giữ được nội dung.
        text = soup.get_text("\n", strip=True)

        for line in text.splitlines():
            line = re.sub(r"\s+", " ", line).strip()
            line = remove_invalid_xml_chars(line)
            if line:
                paragraphs.append(line)

    # Một số trang có đoạn lặp do HTML lồng nhau bất thường.
    # Không tự ý loại đoạn trùng vì truyện có thể cố tình lặp câu.
    output = []
    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if paragraph:
            output.append(
                f"<p>{html.escape(paragraph, quote=False)}</p>"
            )

    return "\n".join(output)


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
        log(f"⚠️ Không tìm thấy vùng nội dung chương: {url}")
        return None

    # Không xóa div/span vì nhiều website đặt nội dung chương bên trong chúng.
    for tag in content.find_all([
        "script", "style", "ins", "iframe", "button",
        "form", "noscript", "svg", "canvas", "img",
    ]):
        tag.decompose()

    cleaned = clean_chapter_html(str(content))
    return cleaned if cleaned.strip() else None


# ============================================================
# LẤY THÔNG TIN TRUYỆN / ẢNH BÌA
# ============================================================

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
        text = re.sub(
            r"^(Tác giả|Author)\s*[:：]\s*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()

        if text:
            return text

    return "Không rõ tác giả"


def extract_cover_url(soup: BeautifulSoup):
    img_tag = (
        soup.select_one(".book img")
        or soup.select_one(".truyen-info img")
        or soup.select_one(".info img")
        or soup.select_one("div.book img")
        or soup.select_one(".img-responsive")
        or soup.select_one("img[itemprop='image']")
    )

    if img_tag:
        for attr in (
            "data-src", "data-lazy-src", "data-original",
            "src", "srcset",
        ):
            val = img_tag.get(attr)
            if val and val.strip():
                return (
                    val.strip().split(",")[0].split()[0]
                    if attr == "srcset"
                    else val.strip()
                )

    info_section = soup.select_one(
        ".col-info, .truyen-info, .book-info"
    )

    if info_section:
        first_img = info_section.select_one("img")
        if first_img:
            for attr in (
                "data-src", "data-lazy-src", "data-original", "src"
            ):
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
    headers = {"Referer": referer_url}

    try:
        resp = scraper.get(
            cover_url,
            headers=headers,
            timeout=20,
        )
        ctype = resp.headers.get("Content-Type", "").lower()

        if (
            resp.status_code == 200
            and len(resp.content) > 500
            and b"<html" not in resp.content[:300].lower()
            and ("image/" in ctype or not ctype)
        ):
            return resp.content, ctype

        log(
            "⚠️ Scraper tải ảnh chưa đạt | "
            f"status={resp.status_code} | type={ctype} | "
            f"size={len(resp.content)}"
        )

    except Exception as e:
        log(f"⚠️ Scraper lỗi khi tải ảnh: {e}")

    try:
        mobile_headers = {
            "User-Agent": (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) "
                "Version/17.0 Mobile/15E148 Safari/604.1"
            ),
            "Referer": referer_url,
            "Accept": "image/*,*/*;q=0.8",
        }

        resp = requests.get(
            cover_url,
            headers=mobile_headers,
            timeout=20,
        )
        ctype = resp.headers.get("Content-Type", "").lower()

        if (
            resp.status_code == 200
            and len(resp.content) > 500
            and b"<html" not in resp.content[:300].lower()
            and ("image/" in ctype or not ctype)
        ):
            return resp.content, ctype

        log(
            "⚠️ Requests tải ảnh thất bại | "
            f"status={resp.status_code} | type={ctype} | "
            f"size={len(resp.content)}"
        )

    except Exception as e:
        log(f"⚠️ Requests lỗi khi tải ảnh: {e}")

    return None, ""


def convert_cover_to_jpeg(img_bytes: bytes):
    """Chuyển mọi ảnh bìa hợp lệ thành JPEG RGB."""
    try:
        image = Image.open(BytesIO(img_bytes))
        image.load()

        # Xử lý ảnh có nền trong suốt.
        if image.mode in ("RGBA", "LA") or (
            image.mode == "P" and "transparency" in image.info
        ):
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, "white")
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        else:
            image = image.convert("RGB")

        # Giới hạn ảnh quá lớn để file EPUB không phình bất thường.
        image.thumbnail((1800, 2400), Image.Resampling.LANCZOS)

        output = BytesIO()
        image.save(
            output,
            format="JPEG",
            quality=90,
            optimize=True,
        )
        return output.getvalue()

    except Exception as e:
        log(f"❌ Không thể chuyển ảnh bìa sang JPEG: {e}")
        return None


# ============================================================
# QUÉT DANH SÁCH CHƯƠNG
# ============================================================

def normalize_url(url: str) -> str:
    return url.strip()


def collect_chapter_links(story_url: str, main_soup: BeautifulSoup):
    parsed_url = urlparse(story_url)
    base_domain = f"{parsed_url.scheme}://{parsed_url.netloc}"
    story_path = parsed_url.path.rstrip("/")

    links = []
    seen_chapters = set()
    current_page_url = story_url
    page_num = 1
    visited_pages = set()

    while (
        current_page_url
        and current_page_url not in visited_pages
        and page_num <= MAX_STORY_PAGES
    ):
        visited_pages.add(current_page_url)

        soup = (
            main_soup
            if current_page_url == story_url
            else get_soup(current_page_url)
        )

        if not soup:
            break

        chapter_tags = soup.select(
            "#list-chapter a, .list-chapter a, "
            ".chapter-list a, .zaraz-list a"
        )

        if not chapter_tags:
            break

        new_chapters_in_page = 0

        for a in chapter_tags:
            href = a.get("href", "").strip()
            if not href:
                continue

            full_url = urljoin(base_domain, href)
            full_url = normalize_url(full_url)

            # Chỉ lấy link thuộc đường dẫn truyện hiện tại.
            if urlparse(full_url).netloc != parsed_url.netloc:
                continue

            chapter_path = urlparse(full_url).path.rstrip("/")
            if story_path and not (
                chapter_path == story_path
                or chapter_path.startswith(story_path + "/")
            ):
                continue

            name = a.get_text(" ", strip=True)
            if not name or full_url in seen_chapters:
                continue

            seen_chapters.add(full_url)
            links.append({
                "name": name,
                "url": full_url,
            })
            new_chapters_in_page += 1

        if new_chapters_in_page == 0:
            break

        pagination_links = soup.select(
            ".pagination a, .pages a"
        )

        next_url = None

        for p_link in pagination_links:
            text_p = p_link.get_text(" ", strip=True)
            rel = p_link.get("rel", [])
            href = p_link.get("href")

            if not href:
                continue

            if (
                "next" in rel
                or "Trang sau" in text_p
                or text_p == ">"
                or text_p == "»"
                or text_p == str(page_num + 1)
            ):
                next_url = href
                break

        if next_url:
            next_full_url = urljoin(base_domain, next_url)

            if next_full_url == current_page_url:
                break

            current_page_url = next_full_url
            page_num += 1

        else:
            # Dự phòng cho website dùng dạng /trang-2/
            if page_num < MAX_STORY_PAGES:
                if story_url.endswith("/"):
                    guessed_url = (
                        f"{story_url}trang-{page_num + 1}/"
                    )
                else:
                    guessed_url = (
                        f"{story_url}/trang-{page_num + 1}/"
                    )

                if guessed_url in visited_pages:
                    break

                current_page_url = guessed_url
                page_num += 1
            else:
                break

        time.sleep(PAGE_DELAY)

    return links


# ============================================================
# TẠO EPUB
# ============================================================

def create_epub_book(
    title: str,
    author: str,
    chapters_data: list,
    cover_bytes=None,
):
    book = epub.EpubBook()

    safe_identifier = re.sub(r"\W+", "", title, flags=re.UNICODE)
    if not safe_identifier:
        safe_identifier = "truyen"

    book.set_identifier("truyen_" + safe_identifier)
    book.set_title(title)
    book.set_language("vi")
    book.add_author(author)
    book.add_metadata(
        "DC",
        "description",
        f"Truyện {title} - Được tạo bằng bot Telegram.",
    )

    # CSS đơn giản, ưu tiên bố cục reflowable.
    style = epub.EpubItem(
        uid="style_default",
        file_name="style/default.css",
        media_type="text/css",
        content=EPUB_CSS.encode("utf-8"),
    )
    book.add_item(style)

    # Ảnh bìa luôn được chuyển thành JPEG.
    if cover_bytes:
        try:
            book.set_cover("cover.jpg", cover_bytes)
            log("✅ Đã thêm ảnh bìa JPEG vào EPUB")
        except Exception as e:
            log(f"⚠️ Không thể thêm ảnh bìa: {e}")

    chapter_items = []

    for index, item in enumerate(chapters_data, start=1):
        chapter_name = item["name"]
        body_html = item["content"]

        chap = epub.EpubHtml(
            title=chapter_name,
            file_name=f"text/chapter_{index:04d}.xhtml",
            lang="vi",
        )

        chap.content = (
            f'<h2>{html.escape(chapter_name, quote=False)}</h2>\n'
            f"{body_html}"
        )

        chap.add_item(style)
        book.add_item(chap)
        chapter_items.append(chap)

    # Mục lục và thứ tự đọc.
    book.toc = tuple(chapter_items)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + chapter_items

    return book


# ============================================================
# XỬ LÝ TIN NHẮN TELEGRAM
# ============================================================

async def handle_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not update.message or not update.message.text:
        return

    urls = re.findall(
        r"https?://[^\s]+",
        update.message.text,
    )

    if not urls:
        return

    status = await update.message.reply_text(
        "⏳ Đang kết nối và quét danh sách chương..."
    )

    story_url = urls[0].strip().rstrip(".,!?)")
    log(f"▶️ Bắt đầu xử lý link: {story_url}")

    main_soup = get_soup(story_url)

    if not main_soup:
        await status.edit_text(
            "❌ Không thể kết nối tới trang truyện. "
            "Website có thể đang chặn hoặc link không hợp lệ."
        )
        return

    title_el = (
        main_soup.select_one("h1")
        or main_soup.select_one(".title")
        or main_soup.select_one(".truyen-title")
        or main_soup.select_one("[itemprop='name']")
    )

    if title_el:
        title = title_el.get_text(" ", strip=True)
    else:
        page_title = main_soup.select_one("title")
        title = (
            page_title.get_text(" ", strip=True)
            if page_title
            else "Truyện"
        )

    if "|" in title:
        title = title.split("|")[0].strip()

    title = re.sub(
        r"\s*-\s*(Truyện.*|Đọc.*)$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()

    if not title:
        title = "Truyện Không Tên"

    author = extract_author(main_soup)

    raw_cover_url = extract_cover_url(main_soup)
    full_cover_url = (
        urljoin(story_url, raw_cover_url)
        if raw_cover_url
        else None
    )

    log(
        f"📖 Truyện: {title} | Tác giả: {author} | "
        f"Cover: {full_cover_url}"
    )

    # Quét link chương.
    links = collect_chapter_links(story_url, main_soup)

    if not links:
        await status.edit_text(
            "❌ Không tìm thấy chương nào. "
            "Có thể website đã thay đổi cấu trúc danh sách chương."
        )
        return

    await status.edit_text(
        f"📚 {title}\n"
        f"✅ Quét được {len(links)} chương.\n"
        "Đang tải nội dung..."
    )

    # Tải ảnh bìa.
    cover_jpeg = None

    if full_cover_url:
        img_bytes, _ctype = fetch_cover_bytes(
            full_cover_url,
            story_url,
        )

        if img_bytes:
            cover_jpeg = convert_cover_to_jpeg(img_bytes)

    # Tải nội dung từng chương.
    chapters_data = []
    failed_count = 0

    for i, item in enumerate(links):
        body_html = download_chapter(item["url"])

        if body_html:
            chapters_data.append({
                "name": item["name"],
                "content": body_html,
            })
        else:
            failed_count += 1
            log(
                f"⚠️ Không tải được chương {i + 1}: "
                f"{item['name']} | {item['url']}"
            )

        if i % 10 == 0 or i == len(links) - 1:
            pct = int(((i + 1) / len(links)) * 100)

            try:
                await status.edit_text(
                    f"📚 {title}\n"
                    f"⏳ Đang tải: {pct}%\n"
                    f"({i + 1}/{len(links)})\n"
                    f"✅ Thành công: {len(chapters_data)}\n"
                    f"❌ Thất bại: {failed_count}"
                )
            except Exception:
                pass

        time.sleep(CHAPTER_DELAY)

    if not chapters_data:
        await status.edit_text(
            "❌ Không tải được nội dung chương nào. "
            "Website có thể đã thay đổi cấu trúc hoặc chặn bot."
        )
        return

    # Tạo EPUB.
    await status.edit_text(
        f"📚 {title}\n"
        f"📦 Đang đóng gói EPUB..."
    )

    book = create_epub_book(
        title=title,
        author=author,
        chapters_data=chapters_data,
        cover_bytes=cover_jpeg,
    )

    safe_title = re.sub(
        r'[\\/*?:"<>|]',
        "",
        title,
    ).strip()

    safe_title = safe_title or "Truyen"
    file_name = f"{safe_title}.epub"

    try:
        epub.write_epub(file_name, book)
    except Exception as e:
        log(f"❌ Lỗi tạo EPUB: {e}")
        await status.edit_text(
            f"❌ Không thể tạo EPUB: {e}"
        )
        return

    # Gửi file Telegram.
    cover_status = (
        "Ảnh bìa JPEG + mục lục"
        if cover_jpeg
        else "Mục lục đầy đủ (không có ảnh bìa)"
    )

    await status.edit_text(
        "⬆️ Đang gửi file EPUB qua Telegram..."
    )

    try:
        with open(file_name, "rb") as f:
            await update.message.reply_document(
                document=f,
                filename=file_name,
                caption=(
                    f"✅ Xong: {title}\n"
                    f"✍️ Tác giả: {author}\n"
                    f"📖 {len(chapters_data)}/{len(links)} chương\n"
                    f"📝 Chương lỗi: {failed_count}\n"
                    f"📚 {cover_status}"
                ),
            )

    except Exception as e:
        log(f"❌ Lỗi gửi file Telegram: {e}")
        await status.edit_text(
            f"❌ Tạo EPUB xong nhưng gửi Telegram thất bại: {e}"
        )

    finally:
        if os.path.exists(file_name):
            try:
                os.remove(file_name)
            except OSError:
                pass

    try:
        await status.delete()
    except Exception:
        pass


# ============================================================
# KHỞI ĐỘNG BOT
# ============================================================

def main():
    threading.Thread(
        target=run_web_server,
        daemon=True,
    ).start()

    if not BOT_TOKEN:
        log("❌ Thiếu BOT_TOKEN_TRUYENFULL hoặc BOT_TOKEN!")
        return

    log("🚀 Bot đang khởi động polling...")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message,
        )
    )

    app.run_polling(
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
