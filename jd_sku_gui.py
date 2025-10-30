# jd_sku_gui.py
import re
import time
import random
import threading
import queue
import requests
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import pandas as pd

# ----------- 解析与抓取逻辑 -----------

SKU_REGEX = re.compile(r'data-sku\s*=\s*"[ ]*?(\d{6,})"', re.IGNORECASE)

# 目标块（仅在包含 “能效网规格型号” 的 item 区域内提取 adaptive/text）
# 保留原变量名与用法不变：parse_model_from_html() 里仍用 MODEL_BLOCK_REGEX.findall(...)
MODEL_BLOCK_REGEX = re.compile(
    r'''
    <div[^>]*class=["']item["'][^>]*>            # item 容器
    .*?
    <div[^>]*class=["']name["'][^>]*>            # 标题 name
    \s*能效网规格型号\s*                           # 只匹配“能效网规格型号”
    </div>
    .*?
    <div[^>]*class=["']adaptive["'][^>]*>        # adaptive 包裹
    \s*
      <div[^>]*class=["']text["'][^>]*>          # text 内为型号
      \s*([^<]+?)\s*
      </div>
    ''',
    re.IGNORECASE | re.DOTALL | re.VERBOSE,
)

# 若主规则失败，兜底在整页搜“型号：XXXX / Model：XXXX / 型號：XXXX”
MODEL_FALLBACK_REGEXES = [
    re.compile(r'型号[:：]\s*([A-Za-z0-9\-\._\(\)\/ ]{2,50})', re.IGNORECASE),
    re.compile(r'型號[:：]\s*([A-Za-z0-9\-\._\(\)\/ ]{2,50})', re.IGNORECASE),
    re.compile(r'Model\s*[:：]\s*([A-Za-z0-9\-\._\(\)\/ ]{2,50})', re.IGNORECASE),
]

def extract_skus(html: str):
    return list(dict.fromkeys(SKU_REGEX.findall(html or "")))  # 去重且保持顺序

def build_link(sku: str):
    return f"https://item.jd.com/{sku}.html"

def choose_best_model(candidates):
    # 选择最长且含字母/数字的
    if not candidates:
        return None
    candidates = [c.strip() for c in candidates if c and re.search(r'[A-Za-z0-9]', c)]
    if not candidates:
        return None
    return max(candidates, key=len)

def parse_model_from_html(html: str):
    # 1) 先按 adaptive/text 块提取（限定在“能效网规格型号”的 item 内）
    blocks = MODEL_BLOCK_REGEX.findall(html or "")
    model = choose_best_model(blocks)
    if model:
        return model

    # 2) 兜底：扫描“型号/Model/型號”模式
    fallbacks = []
    for rx in MODEL_FALLBACK_REGEXES:
        for m in rx.findall(html or ""):
            fallbacks.append(m.strip())
    model = choose_best_model(fallbacks)
    if model:
        return model

    # 3) 再兜底：找像 “BCD-xxx(...)” 这种带括号的型号串
    maybe = re.findall(r'[A-Z]{2,5}[-/]?[A-Za-z0-9]+\([A-Za-z0-9\-]+\)', html or "")
    model = choose_best_model(maybe)
    return model

def fetch_with_retries(url, headers, max_retries=3, timeout=20, sleep_min=2, sleep_max=5):
    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
            if resp.status_code == 200:
                return resp.text, 200, None
            else:
                err = f"HTTP {resp.status_code}"
        except Exception as e:
            err = str(e)
        # 失败时随机等待
        if attempt < max_retries:
            time.sleep(random.uniform(sleep_min, sleep_max))
        else:
            return None, None, err
    return None, None, "unknown error"

# ----------- GUI -----------

class JDGui(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("JD SKU → 商品链接 → 抓取型号 工具")
        self.geometry("1000x720")
        self.minsize(960, 640)

        self._build_widgets()
        self.tasks = queue.Queue()
        self.fetch_thread = None
        self.stop_flag = threading.Event()

    def _build_widgets(self):
        # 顶部：HTTP 头部设置
        head_frame = ttk.LabelFrame(self, text="请求头设置（必须填写你的浏览器 Cookie，建议把 UA 也粘过来）")
        head_frame.pack(fill="x", padx=10, pady=8)

        ttk.Label(head_frame, text="User-Agent：").grid(row=0, column=0, sticky="e", padx=6, pady=6)
        self.ua_var = tk.StringVar(value="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0")
        ttk.Entry(head_frame, textvariable=self.ua_var).grid(row=0, column=1, sticky="we", padx=6, pady=6)

        ttk.Label(head_frame, text="Accept-Language：").grid(row=0, column=2, sticky="e", padx=6, pady=6)
        self.lang_var = tk.StringVar(value="zh-CN,zh;q=0.9,en;q=0.8")
        ttk.Entry(head_frame, textvariable=self.lang_var, width=30).grid(row=0, column=3, sticky="we", padx=6, pady=6)

        ttk.Label(head_frame, text="Cookie（整串）：").grid(row=1, column=0, sticky="ne", padx=6, pady=6)
        self.cookie_text = tk.Text(head_frame, height=3)
        self.cookie_text.grid(row=1, column=1, columnspan=3, sticky="we", padx=6, pady=6)

        head_frame.grid_columnconfigure(1, weight=1)
        head_frame.grid_columnconfigure(3, weight=1)

        # 中部：粘贴区 + 操作按钮
        paste_frame = ttk.LabelFrame(self, text="粘贴含 data-sku 的 HTML 片段（可从已登录后的页面复制）")
        paste_frame.pack(fill="both", expand=False, padx=10, pady=8)

        self.html_text = tk.Text(paste_frame, height=10)
        self.html_text.pack(fill="both", expand=True, padx=6, pady=6)

        btn_row = ttk.Frame(self)
        btn_row.pack(fill="x", padx=10, pady=4)

        self.btn_parse = ttk.Button(btn_row, text="解析 SKU → 生成链接", command=self.on_parse_skus)
        self.btn_parse.pack(side="left", padx=4)

        self.btn_fetch = ttk.Button(btn_row, text="抓取型号（使用上面的 Cookie/UA）", command=self.on_fetch_models, state="disabled")
        self.btn_fetch.pack(side="left", padx=4)

        self.btn_stop = ttk.Button(btn_row, text="停止抓取", command=self.on_stop, state="disabled")
        self.btn_stop.pack(side="left", padx=4)

        self.btn_export_csv = ttk.Button(btn_row, text="导出 CSV", command=lambda: self.on_export(fmt="csv"), state="disabled")
        self.btn_export_csv.pack(side="right", padx=4)

        self.btn_export_xlsx = ttk.Button(btn_row, text="导出 Excel", command=lambda: self.on_export(fmt="xlsx"), state="disabled")
        self.btn_export_xlsx.pack(side="right", padx=4)

        # 结果表
        table_frame = ttk.LabelFrame(self, text="结果")
        table_frame.pack(fill="both", expand=True, padx=10, pady=6)

        columns = ("link", "model", "status")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=12)
        self.tree.heading("link", text="商品链接")
        self.tree.heading("model", text="型号")
        self.tree.heading("status", text="状态")
        self.tree.column("link", width=420, anchor="w")
        self.tree.column("model", width=240, anchor="w")
        self.tree.column("status", width=140, anchor="w")
        self.tree.pack(fill="both", expand=True, side="left")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")

        # 日志
        log_frame = ttk.LabelFrame(self, text="日志")
        log_frame.pack(fill="both", expand=False, padx=10, pady=6)
        self.log_text = tk.Text(log_frame, height=8, state="disabled")
        self.log_text.pack(fill="both", expand=True, padx=6, pady=6)

        # 数据
        self.rows = []  # list of dict: {sku, link, model, status}

    # ------- 交互逻辑 -------

    def log(self, msg):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{time.strftime('%H:%M:%S')}  {msg}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def on_parse_skus(self):
        html = self.html_text.get("1.0", "end")
        skus = extract_skus(html)
        if not skus:
            messagebox.showwarning("提示", "没有在粘贴内容中找到 data-sku。请确认复制的是包含商品卡片的 HTML。")
            return

        # 清空旧结果
        for i in self.tree.get_children():
            self.tree.delete(i)
        self.rows.clear()

        for sku in skus:
            link = build_link(sku)
            self.rows.append({"sku": sku, "link": link, "model": "", "status": "待抓取"})
            self.tree.insert("", "end", values=(link, "", "待抓取"))

        self.log(f"解析到 {len(skus)} 个 SKU。")
        # 允许抓取与导出
        self.btn_fetch.configure(state="normal")
        self.btn_export_csv.configure(state="normal")
        self.btn_export_xlsx.configure(state="normal")

    def _current_headers(self):
        ua = self.ua_var.get().strip()
        lang = self.lang_var.get().strip() or "zh-CN,zh;q=0.9,en;q=0.8"
        cookie = self.cookie_text.get("1.0", "end").strip()

        if not cookie:
            messagebox.showwarning("缺少 Cookie", "请粘贴已登录浏览器里的整串 Cookie。")
            return None

        headers = {
            "User-Agent": ua or "Mozilla/5.0",
            "Accept-Language": lang,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://search.jd.com/",
            "Cookie": cookie,
            "Connection": "close",
        }
        return headers

    def on_fetch_models(self):
        headers = self._current_headers()
        if headers is None:
            return

        # 启动抓取线程
        if self.fetch_thread and self.fetch_thread.is_alive():
            messagebox.showinfo("提示", "抓取已在进行中。")
            return

        self.stop_flag.clear()
        self.btn_fetch.configure(state="disabled")
        self.btn_stop.configure(state="normal")

        self.fetch_thread = threading.Thread(target=self._do_fetch_loop, args=(headers,), daemon=True)
        self.fetch_thread.start()

    def on_stop(self):
        self.stop_flag.set()
        self.btn_stop.configure(state="disabled")
        self.btn_fetch.configure(state="normal")
        self.log("已请求停止抓取。")

    def _refresh_table_row(self, idx, row):
        # 更新第 idx 行显示
        item_id = self.tree.get_children()[idx]
        self.tree.item(item_id, values=(row["link"], row.get("model", ""), row.get("status", "")))

    def _do_fetch_loop(self, headers):
        for idx, row in enumerate(self.rows):
            if self.stop_flag.is_set():
                break

            # 已抓过则跳过
            if row.get("status") in ("成功", "已完成"):
                continue

            link = row["link"]
            self.log(f"抓取：{link}")
            # 访问
            html, code, err = fetch_with_retries(
                link, headers,
                max_retries=3, timeout=25,
                sleep_min=2, sleep_max=5
            )
            if html and code == 200:
                model = parse_model_from_html(html)
                if model:
                    row["model"] = model
                    row["status"] = "成功"
                    self.log(f"→ 成功：{model}")
                else:
                    row["status"] = "未找到型号"
                    self.log("→ 未找到型号块（adaptive/text），已尝试兜底规则。")
            else:
                row["status"] = f"失败：{err or code}"
                self.log(f"→ 失败：{err or code}")

            # 刷新 UI
            self._refresh_table_row(idx, row)

            # 间隔（访问下一条）
            if idx < len(self.rows) - 1 and not self.stop_flag.is_set():
                time.sleep(random.uniform(2, 5))

        self.btn_stop.configure(state="disabled")
        self.btn_fetch.configure(state="normal")
        self.log("抓取结束。")

    def on_export(self, fmt="xlsx"):
        if not self.rows:
            messagebox.showwarning("提示", "没有可导出的数据。")
            return
        df = pd.DataFrame(
            [{"链接": r["link"], "型号": r.get("model", ""), "状态": r.get("status", "")} for r in self.rows]
        )

        if fmt == "xlsx":
            path = filedialog.asksaveasfilename(
                title="保存为 Excel",
                defaultextension=".xlsx",
                filetypes=[("Excel 文件", "*.xlsx")],
                initialfile="jd_models.xlsx"
            )
            if path:
                try:
                    df.to_excel(path, index=False)
                    self.log(f"已导出：{path}")
                    messagebox.showinfo("成功", f"已导出：{path}")
                except Exception as e:
                    messagebox.showerror("导出失败", str(e))
        else:
            path = filedialog.asksaveasfilename(
                title="保存为 CSV",
                defaultextension=".csv",
                filetypes=[("CSV 文件", "*.csv")],
                initialfile="jd_models.csv"
            )
            if path:
                try:
                    df.to_csv(path, index=False, encoding="utf_8_sig")
                    self.log(f"已导出：{path}")
                    messagebox.showinfo("成功", f"已导出：{path}")
                except Exception as e:
                    messagebox.showerror("导出失败", str(e))

if __name__ == "__main__":
    JDGui().mainloop()
