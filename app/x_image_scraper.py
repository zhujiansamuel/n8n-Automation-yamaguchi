"""
X (Twitter) Image Scraper
- 使用 twscrape 抓取指定账号的推文
- 按关键词过滤含图推文
- 批量下载图片到本地
"""

import asyncio
import os
import re
from datetime import datetime, timezone

import aiohttp
import twscrape

# ============================================================
# 配置区（占位符，请替换为实际值）
# ============================================================

# 目标账号用户名（不含 @）
TARGET_USERNAME = "TARGET_USERNAME_HERE"

# 筛选关键词列表（推文文本包含任一关键词即匹配）
KEYWORDS = ["keyword1", "keyword2", "keyword3"]

# 抓取时间范围（过去6个月）
SINCE_DATE = "2025-09-12"
UNTIL_DATE = "2026-03-12"

# 图片保存目录
OUTPUT_DIR = "./downloaded_images"

# X 小号账号信息（用于 twscrape 账号池）
ACCOUNTS = [
    ("account1_username", "account1_password", "email1@example.com", "email1_password"),
    ("account2_username", "account2_password", "email2@example.com", "email2_password"),
]

# 并发下载数
MAX_CONCURRENT_DOWNLOADS = 5

# 请求间隔（秒）
REQUEST_DELAY = 1.5

# ============================================================
# 调试输出工具
# ============================================================

DEBUG = True


def log(msg: str, level: str = "INFO"):
    """带时间戳的调试输出"""
    if DEBUG or level in ("INFO", "ERROR"):
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{timestamp}] [{level}] {msg}")


def log_debug(msg: str):
    log(msg, "DEBUG")


def log_error(msg: str):
    log(msg, "ERROR")


# ============================================================
# 账号池初始化
# ============================================================

async def init_account_pool(api: twscrape.API):
    """初始化 twscrape 账号池"""
    log("正在初始化账号池...")

    for username, password, email, email_password in ACCOUNTS:
        log_debug(f"  添加账号: {username}")
        await api.pool.add_account(username, password, email, email_password)

    log("正在登录所有账号...")
    await api.pool.login_all()

    # 打印账号池状态
    accounts = await api.pool.accounts_info()
    for acc_info in accounts.values():
        log_debug(f"  账号 {acc_info['username']}: active={acc_info['active']}")

    log(f"账号池初始化完成，共 {len(accounts)} 个账号")


# ============================================================
# 推文抓取
# ============================================================

def matches_keywords(text: str, keywords: list[str]) -> bool:
    """检查推文文本是否包含任一关键词（不区分大小写）"""
    text_lower = text.lower()
    return any(kw.lower() in text_lower for kw in keywords)


def extract_media_urls(tweet) -> list[str]:
    """从推文中提取图片 URL（获取最高清版本）"""
    urls = []
    if tweet.media and tweet.media.photos:
        for photo in tweet.media.photos:
            # 使用原图质量
            url = photo.url
            if "?" not in url:
                url += "?format=jpg&name=orig"
            urls.append(url)
    return urls


async def fetch_tweets(api: twscrape.API) -> list[dict]:
    """抓取目标账号的推文并按关键词过滤"""

    log(f"正在查找用户: @{TARGET_USERNAME}")
    user = await api.user_by_login(TARGET_USERNAME)
    if not user:
        log_error(f"未找到用户: @{TARGET_USERNAME}")
        return []
    log(f"找到用户: @{user.username} (ID: {user.id}, 推文数: {user.statusesCount})")

    # 构建搜索查询
    query = f"from:{TARGET_USERNAME} since:{SINCE_DATE} until:{UNTIL_DATE} filter:images"
    log(f"搜索查询: {query}")

    matched_tweets = []
    total_scanned = 0
    total_with_images = 0

    log("开始抓取推文...")
    async for tweet in api.search(query):
        total_scanned += 1

        # 打印进度
        if total_scanned % 50 == 0:
            log(f"  已扫描 {total_scanned} 条推文，已匹配 {len(matched_tweets)} 条")

        # 提取图片 URL
        media_urls = extract_media_urls(tweet)
        if not media_urls:
            continue
        total_with_images += 1

        # 关键词过滤
        tweet_text = tweet.rawContent or ""
        if not matches_keywords(tweet_text, KEYWORDS):
            log_debug(f"  [跳过] 不匹配关键词: {tweet_text[:80]}...")
            continue

        tweet_date = tweet.date.strftime("%Y-%m-%d")
        log_debug(f"  [匹配] {tweet_date} | {len(media_urls)}张图 | {tweet_text[:60]}...")

        matched_tweets.append({
            "id": tweet.id,
            "date": tweet_date,
            "text": tweet_text[:100],
            "media_urls": media_urls,
        })

        await asyncio.sleep(REQUEST_DELAY)

    log("=" * 60)
    log(f"抓取完成:")
    log(f"  总扫描推文数: {total_scanned}")
    log(f"  含图片推文数: {total_with_images}")
    log(f"  关键词匹配数: {len(matched_tweets)}")
    total_images = sum(len(t["media_urls"]) for t in matched_tweets)
    log(f"  待下载图片数: {total_images}")
    log("=" * 60)

    return matched_tweets


# ============================================================
# 图片下载
# ============================================================

def sanitize_filename(text: str, max_len: int = 30) -> str:
    """将推文文本转为安全文件名片段"""
    text = re.sub(r'[\\/*?:"<>|\n\r\t]', '', text)
    text = text.strip()[:max_len]
    return text or "no_text"


async def download_image(
    session: aiohttp.ClientSession,
    url: str,
    filepath: str,
    semaphore: asyncio.Semaphore,
):
    """下载单张图片"""
    async with semaphore:
        try:
            async with session.get(url) as resp:
                if resp.status == 200:
                    content = await resp.read()
                    with open(filepath, "wb") as f:
                        f.write(content)
                    size_kb = len(content) / 1024
                    log_debug(f"  [下载完成] {os.path.basename(filepath)} ({size_kb:.1f} KB)")
                    return True
                else:
                    log_error(f"  [下载失败] HTTP {resp.status}: {url}")
                    return False
        except Exception as e:
            log_error(f"  [下载异常] {url}: {e}")
            return False


async def download_all_images(matched_tweets: list[dict]):
    """批量下载所有匹配推文的图片"""

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    log(f"图片保存目录: {os.path.abspath(OUTPUT_DIR)}")

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
    tasks = []

    async with aiohttp.ClientSession() as session:
        for tweet in matched_tweets:
            tweet_date = tweet["date"]
            text_slug = sanitize_filename(tweet["text"])

            for idx, url in enumerate(tweet["media_urls"]):
                ext = "jpg"
                filename = f"{tweet_date}_{tweet['id']}_{idx+1}_{text_slug}.{ext}"
                filepath = os.path.join(OUTPUT_DIR, filename)

                if os.path.exists(filepath):
                    log_debug(f"  [跳过] 已存在: {filename}")
                    continue

                tasks.append(download_image(session, url, filepath, semaphore))

        log(f"开始下载 {len(tasks)} 张图片（并发数: {MAX_CONCURRENT_DOWNLOADS}）...")
        results = await asyncio.gather(*tasks)

    success = sum(1 for r in results if r)
    failed = sum(1 for r in results if not r)
    log("=" * 60)
    log(f"下载完成:")
    log(f"  成功: {success}")
    log(f"  失败: {failed}")
    log(f"  保存位置: {os.path.abspath(OUTPUT_DIR)}")
    log("=" * 60)


# ============================================================
# 主流程
# ============================================================

async def main():
    log("=" * 60)
    log("X Image Scraper 启动")
    log(f"  目标账号: @{TARGET_USERNAME}")
    log(f"  关键词: {KEYWORDS}")
    log(f"  时间范围: {SINCE_DATE} ~ {UNTIL_DATE}")
    log(f"  调试模式: {'开启' if DEBUG else '关闭'}")
    log("=" * 60)

    # 检查配置
    if TARGET_USERNAME == "TARGET_USERNAME_HERE":
        log_error("请先修改 TARGET_USERNAME 为目标账号用户名！")
        return
    if ACCOUNTS[0][0] == "account1_username":
        log_error("请先修改 ACCOUNTS 为你的 X 小号信息！")
        return

    api = twscrape.API()

    # Step 1: 初始化账号池
    await init_account_pool(api)

    # Step 2: 抓取并过滤推文
    matched_tweets = await fetch_tweets(api)

    if not matched_tweets:
        log("没有找到匹配的推文，退出。")
        return

    # Step 3: 下载图片
    await download_all_images(matched_tweets)

    log("全部完成！")


if __name__ == "__main__":
    asyncio.run(main())
