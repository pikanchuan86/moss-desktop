"""特劳特云端状态层：多用户严格隔离的 SQLite 状态库（含用户/会话/记忆/知识库/竞品/情报/值班/收件箱）。"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import settings

_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',
  password_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '新营销任务',
  summary TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0,
  archived INTEGER NOT NULL DEFAULT 0,
  provider TEXT NOT NULL DEFAULT 'auto',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  thinking TEXT NOT NULL DEFAULT '',
  tools_json TEXT NOT NULL DEFAULT '[]',
  attachments_json TEXT NOT NULL DEFAULT '[]',
  citations_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  status TEXT NOT NULL,
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  duration_ms INTEGER,
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'note',
  content TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_items (
  id TEXT PRIMARY KEY,
  category TEXT NOT NULL DEFAULT 'methodology',
  title TEXT NOT NULL,
  content TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  tags_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'draft',
  author_id TEXT NOT NULL DEFAULT '',
  approved_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS competitors (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  category TEXT NOT NULL DEFAULT '',
  website TEXT NOT NULL DEFAULT '',
  positioning TEXT NOT NULL DEFAULT '',
  strengths TEXT NOT NULL DEFAULT '',
  weaknesses TEXT NOT NULL DEFAULT '',
  watch_points TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'rss',
  url TEXT NOT NULL,
  keywords_json TEXT NOT NULL DEFAULT '[]',
  enabled INTEGER NOT NULL DEFAULT 1,
  health TEXT NOT NULL DEFAULT 'unknown',
  last_ok_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intel_items (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL DEFAULT '',
  source_name TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  url TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL UNIQUE,
  published_at TEXT NOT NULL DEFAULT '',
  fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intel_insights (
  id TEXT PRIMARY KEY,
  intel_id TEXT NOT NULL,
  relevance_score INTEGER NOT NULL DEFAULT 50,
  severity TEXT NOT NULL DEFAULT 'daily',
  summary TEXT NOT NULL,
  so_what TEXT NOT NULL DEFAULT '',
  actions_json TEXT NOT NULL DEFAULT '[]',
  citations_json TEXT NOT NULL DEFAULT '[]',
  gate_status TEXT NOT NULL DEFAULT 'passed',
  gate_report_json TEXT NOT NULL DEFAULT '{}',
  review_status TEXT NOT NULL DEFAULT 'published',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  title TEXT NOT NULL,
  prompt TEXT NOT NULL,
  job_type TEXT NOT NULL DEFAULT 'chat',
  provider TEXT NOT NULL DEFAULT 'auto',
  interval_minutes INTEGER NOT NULL DEFAULT 0,
  daily_time TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  last_run_at TEXT NOT NULL DEFAULT '',
  next_run_at TEXT NOT NULL DEFAULT '',
  last_status TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inbox_items (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'report',
  schedule_id TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL DEFAULT '',
  citations_json TEXT NOT NULL DEFAULT '[]',
  unread INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
"""

_DEFAULT_KNOWLEDGE = (
    (
        "methodology",
        "STP 定位与差异化价值主张框架",
        "做任何市场策略前必须先回答四问：\n"
        "1. Segmentation（细分）：谁是真正愿意付费/转化的高潜人群？\n"
        "2. Targeting（目标）：现阶段只打哪一个最痛的切口，放弃哪些伪需求？\n"
        "3. Positioning（定位）：相对头号竞品，我们唯一的不可替代差异点是什么？\n"
        "4. Proof（信任状）：有什么可验证的数据、案例或体验证明这个差异点是真的？",
        "特劳特内置营销方法论",
        ["定位", "STP", "策略", "差异化"],
    ),
    (
        "sop",
        "竞品拆解五维分析 SOP",
        "拆解竞品绝不能只抄功能清单，必须输出五维结论：\n"
        "1. 流量来源与获客漏斗（内容/投放/渠道/裂变占比）；\n"
        "2. 核心卖点与话术演变（近 90 天主推心智变化）；\n"
        "3. 定价与商业化钩子（首单/会员/复购设计）；\n"
        "4. 用户真实槽点与差评聚类（可切入的反击点）；\n"
        "5. So What（与我何干）：建议我方在 2 周内落地的 2–3 个具体动作。",
        "特劳特内置营销 SOP",
        ["竞品", "拆解", "增长", "SOP"],
    ),
    (
        "sop",
        "爆款内容与投放素材黄金结构",
        "前 3 秒/首句决定 80% 完播与点击：\n"
        "- Hook（痛点反差/反常识结论/具体数字场景）→\n"
        "- Proof（真实案例/对比实测/数据截图，杜绝空洞形容词）→\n"
        "- Mechanism（一句话讲清为什么有效）→\n"
        "- CTA（低门槛单一行动号召）。\n"
        "发布前必须过三层安检：事实可溯源、数字一致、无广告法极限词。",
        "特劳特内置内容规范",
        ["文案", "内容", "转化", "投放"],
    ),
    (
        "methodology",
        "借势十维心法、80%毛利防线与破圈三化模型",
        "核心原则：顺势是资源充足者的被动向上，借势是起步/挑战者的主动出击——先借后造、借用认知而非从零教育市场。\n"
        "1. 财务与阶段硬红线：产品毛利率低于 80% 不可重投放强推品牌（否则沦为渠道打工）；年销破亿前暂停空转“精准定位”且不做图形 Logo（文字即标识），按实用（低价控预期）vs 非实用（高定价建护城河）双轨起盘。\n"
        "2. 十维借势与卖点四连击：借定势、借万物（贴/靠/要零预算借文化与热点）、借噪声、借感性（去爹味、核心操盘手创意独裁）、借趋势（看风向/摸温度/拼发育，发烧前夜进场）、借杠杆、借对手、借智慧、借偏见、借视角；卖点迭代沿「人无我有 → 人想我先 → 人先我响 → 人响我反」持续升维。\n"
        "3. 破圈三化对抗三大痛点：\n"
        "   - 创意绝对化 → 对抗媒介粉尘化（一眼看懂、15字语言钉 + 视觉锤）；\n"
        "   - 价值观开放化 → 对抗信息茧房化（包容多元或温和挑衅的开放议题）；\n"
        "   - 危机/争议主动化 → 对抗舆论被动化（守住法律底线，72小时引爆—发酵—收割闭环）。\n"
        "4. 平台投放四象限船队：抖音是油轮（小预算启动出港）、小红书是时尚邮轮（重颜值种草）、分众/强线下媒是魔法风帆（跑通后全国打爆）、微博是岸边呐喊（慎当纯转化主力）。",
        "特劳特内置实战方法论",
        ["借势", "破圈", "毛利红线", "创意", "传播", "投放"],
    ),
    (
        "methodology",
        "消费心智三把钥匙、六视角体检与小众红线",
        "1. 打开消费者钱包的三把钥匙：\n"
        "   - 利益（口袋占便宜+心理占便宜）：阶梯式优惠，首单让利最大降门槛；\n"
        "   - 尊重（显得聪明）：用懂行、专业、限量或圈层符号提供智力优越感；\n"
        "   - 习惯（指名购买）：绑定高频场景并配合听觉指令/提醒固化复购。\n"
        "2. 六视角项目体检：上帝视角（周期安全）、社会视角（替代旧行业强度）、经济视角（利润率与模式先进性）、文化视角（引发讨论与争议度）、老板视角（危机感与稀缺性）、用户视角（吐槽却离不开的强刚需）。\n"
        "3. 三性检测与三个一社交工程：产品须具备知识性（有说头）、娱乐性（老板会造瓜）、社交性（能体面发 1 条朋友圈 + 1 条抖音 + 1 条小红书）。\n"
        "4. 小众与社区红线：小众只能做高毛利 To B 专业壁垒或高净值稀缺溢价，「又小众又便宜」必死；社区最后一公里便民小店不做品牌，聚焦社交中心+信息中心+小恩小惠服务中心。",
        "特劳特内置实战方法论",
        ["消费心智", "定价", "小众", "商业体检", "三性检测"],
    ),
    (
        "methodology",
        "主角破局：杠杆四件套、三段报价与事件营销三招",
        "商业闭环：流量 → 心流 → 人流 → 现金 → 名望 → 财富。谁成为用户心智的「主角」，谁就在价值链顶端拿大头。\n"
        "1. 长红三系统与杠杆四件套：必须配齐识别系统 + 独立署名代表作认知系统 + 锐利价值观系统；配合大脑墙 + 金句钉（≤15字）+ 共鸣网 + 利他金（先免费攻击输出70%干货建巴甫洛夫条件反射）。\n"
        "2. 短视频三关与防翻车铁律：依次闯过自恋关 → 自毁关 → 持续关；严守「不追热点、不犯懒、必须有代表作」，警惕起势后陷入过度精致的「布尔乔亚化」，坚持「九浅一深」内容矩阵与整鸡泛流量清库存思维。\n"
        "3. 三段式报价与客户筛选：成本计价（最易被压价）→ 拆分计价（价值显性化）→ 稀缺门槛计价（高商誉+霸王条款反向筛选客户、砍掉应酬返点做正经买卖）。\n"
        "4. 事件营销三招与心智货币：聚焦（7秒记住一句话/一画面）→ 放大（高频刷脸或中心化饱和打穿）→ 重复（对抗遗忘），让名字成为被反复主动提及的「发行货币」（沿被羡慕 → 被喜爱 → 被尊敬三重境界跃迁）。",
        "特劳特内置实战方法论",
        ["主角", "报价", "事件营销", "个人IP", "商业模式"],
    ),
    (
        "methodology",
        "细分人群消费心智地图与三层收入货币",
        "1. 分收入阶层三种货币：高收入人群（好赚不好骗）用「权力货币」（稀缺特权与名气代理）；中等收入（好骗又好赚）用「社交货币」（中产的兜最好掏，最吃新概念与生活方式标签）；低收入（好骗不好赚）用「信用货币」（权威背书与确定性保障）。\n"
        "2. 六级资产焦虑图谱：10万级谈安全 → 100万级谈圈层格局 → 1000万级谈杠杆放大 → 1亿级谈资金效率 → 10亿级谈家族传承 → 100亿级回归终极安全。\n"
        "3. 七大细分人群精准狙击：\n"
        "   - 宝妈心智：一人握自己/孩子/丈夫三份采购权，育儿焦虑使购物成为「心理抓药」，社群裂变极强；\n"
        "   - 女性心智：双面人格口是心非（口头买大牌、结账买平替），核心三钥匙为激发母爱、激发梦幻、激发自卑；\n"
        "   - 中年男性心智：30GB固化硬盘且无主动消费动机（家财多由配偶掌管），大额掏钱只为撑面子或弥补童年缺失；\n"
        "   - 富婆心智：核心痛点为一切都会失去、有钱也买不到，高阶撬动点是「做自己与独立人格」；\n"
        "   - 土豪心智：三大情感软肋——太仗义、受不了温柔、感性凭直觉冲动；\n"
        "   - 宅女心智：代糖饮品/网文/爱情剧/拆快递/快餐游戏/漫展，重护肤且属阶段性状态；\n"
        "   - 宅男心智：逻辑自洽好为人师（严禁讲道理辩论），有效三法器为幼态萌系、最新智能硬件与深度网游；\n"
        "   - 下沉市场三板斧：死磕「自然的、手工的、现摘现杀的」，警惕过度工业精包装被视作智商税。",
        "特劳特内置实战方法论",
        ["人群心智", "宝妈心智", "女性心智", "中产", "下沉市场", "收入货币"],
    ),
    (
        "methodology",
        "品牌三层生意锚定、零认知税命名与高溢价提价术",
        "1. 三层生意与三阶关系锁死：\n"
        "   - 低端（本我/安全感/快乐）→ 亲戚关系（亏本让利拼团）→ 锚点词「省」；\n"
        "   - 中端（自我/体面秩序/温柔）→ 朋友关系（社群陪伴，难赚暴利）→ 锚点词「专业」；\n"
        "   - 高端与超高端（超我/优越感与文化/微带伤感）→ 上下级关系（稀缺配货立权威）→ 锚点词「大师」。初创期用「愤怒」破冰。\n"
        "2. 零认知税五选一命名法：名字＝品类 / 卖点 / 优点 / 心智联想 / 核心动作场景；老名有认知税则微创缝合品类或技术词。\n"
        "3. 同质化提价三板斧与情怀三部曲：限购稀缺 + 祖传/前沿科技术语赋魅 + 高身价代言拉天花板；老品焕新走「讲前浪故事 + 换复古包装 + 建垂类IP」情怀三部曲，以及升级价值观/包装/顺代际规律换代言人。\n"
        "4. 品牌扩圈四阶段：极致专业化 → 知识通俗化 → 内容娱乐化 → 文化学术化；老客留存交产品与优惠，广告专注拉新扎钱，并对老客顺手牵羊提供关联一揽子方案。",
        "特劳特内置实战方法论",
        ["命名", "三层生意", "本我自我超我", "情怀三部曲", "高溢价", "品牌升级"],
    ),
    (
        "methodology",
        "单点爆破、反门票生态、三次借势与B2B议价防御",
        "1. 低禀赋高溢价「少女峰四步单点爆破」：①敢吹（重定义细分第一）②敢贵（免大门低端门票、用高价核心套票立高端）③敢下手（拆解动线+布设九宫格打卡点让用户自费传播）④敢做局（顶流跨界背书）；体量弱于巨头时缩小坐标系做「矮子将军」盆景化美学运营。\n"
        "2. 拒绝「门票依赖症」：文旅与实体绝不做一锤子高门票生意，转向免费引流 + 住宿/体验生态复购与子品牌孵化。\n"
        "3. 甲方砍价三信号与B2B防卑微铁律：开场谈情怀理想＝准备砍8折；讲创业史泛泪＝准备砍5折；称兄道弟提议入股＝一分现金不想掏。严守「不交定金拒单、不签长期锁价、不给返点、直连一号位老板、敢批评做品牌医生」，团队坚持「2老客+1新客」配比与跨行业备胎对冲。\n"
        "4. 成长跃迁与防淘汰体系：三次借势（一线大城市 → 好大哥蛰伏5-10年 → 优质客户小单超预期交付滚出5倍大单）；三次进化（人找信息 → 信息找人 → AI人造信息3D立体数据化）；三长两短（寿命/技能杂交/眼光长 + 不贪不义手短/小步快跑腿短）；七词立派打造排他社群话语体系；创业双核为乐观CEO（马力）配悲观COO（摩擦力）。",
        "特劳特内置实战方法论",
        ["单点爆破", "少女峰", "门票模式", "甲方砍价", "三次借势", "AI数据化", "七词立派"],
    ),
    (
        "sop",
        "粗糙打败精美、智商60文案与事故转故事公关SOP",
        "1. 智商60被动记忆与文案铁律：受众刷广告时处于被动记忆（智商60），必须一秒看懂；牢记「粗糙打败精美」「高级与Low在单次传播中不可兼得」；剥离工艺外壳用「清蒸蟹黄」大白话写带立场的个体宣言，先抛心理钩子再交付物理卖点，并用听觉指令破防。\n"
        "2. 戏剧与破圈节奏：品牌故事用三幕式（卖惨作钩 → 至暗时刻绝处逢生 → 大爱普惠，卖惨必须落到自我和解或励志翻盘双出口）并立强大反派；长短视频用「痛笑泪尿」四点节奏或110分钟痛感前置+5分钟爽感收尾；小众破圈走鸡汤化（20%理+80%情）或段子化，严禁纯工具说教；可用非核心细节「指鹿为马」激发深度评论互动。\n"
        "3. 舆论三原色与三粉协同：公域舆论情绪主导、易被操纵、远离真相且偏袒弱者。按粉底（忠粉兜底）+ 粉饼（大众稳形象）+ 粉刺（黑粉制造热度并免费挑刺产品漏洞）运营，绝不盲目关评删评。\n"
        "4. 黑公关试金石与事故变故事：基本面过硬遇黑公关时借免费聚光灯反证实力引爆热词飞轮；非原则性翻车大方认错或可控主动示弱把「事故」转为「故事」（常备事故锦囊）；牢记「围师必阙留生路」，不赚最后一个铜板、不踩道德制高点测评雷区。",
        "特劳特内置实战SOP",
        ["粗糙打败精美", "智商60", "清蒸蟹黄", "舆论三原色", "三粉", "黑公关", "事故变故事"],
    ),
)


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    settings.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(settings.DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _db(commit: bool = False):
    with _LOCK:
        conn = connect()
        try:
            yield conn
            if commit:
                conn.commit()
        finally:
            conn.close()


def _parse_json(raw: Any, default):
    if isinstance(raw, type(default)):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
            if isinstance(data, type(default)):
                return data
        except Exception:
            return default
    return default


def init_db() -> None:
    with _db(commit=True) as conn:
        conn.executescript(_SCHEMA)
        now = _utc()
        for cat, title, content, source, tags in _DEFAULT_KNOWLEDGE:
            tags_json = json.dumps(tags, ensure_ascii=False)
            row = conn.execute(
                "SELECT id, content, tags_json FROM knowledge_items WHERE author_id='system' AND title=? LIMIT 1",
                (title,),
            ).fetchone()
            if not row:
                conn.execute(
                    "INSERT INTO knowledge_items(id, category, title, content, source, tags_json, status, author_id, approved_by, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,'approved','system','system',?,?)",
                    (str(uuid.uuid4()), cat, title, content, source, tags_json, now, now),
                )
            elif row["content"] != content or row["tags_json"] != tags_json:
                conn.execute(
                    "UPDATE knowledge_items SET category=?, content=?, source=?, tags_json=?, updated_at=? WHERE id=?",
                    (cat, content, source, tags_json, now, row["id"]),
                )


# ---------------------------------------------------------------- Users


def user_count() -> int:
    with _db() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def create_user(email: str, name: str, password_hash: str, role: str = "member") -> dict[str, Any]:
    now = _utc()
    uid = str(uuid.uuid4())
    clean_email = email.strip().lower()
    clean_name = name.strip() or clean_email.split("@")[0]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO users(id, email, name, role, password_hash, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (uid, clean_email, clean_name, role, password_hash, now, now),
        )
        row = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users WHERE id=?", (uid,)).fetchone()
        return dict(row)


def get_user_by_email(email: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        return dict(row) if row else None


def get_user(user_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else None


def list_users() -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users ORDER BY created_at ASC").fetchall()
        return [dict(r) for r in rows]


def update_user_role(user_id: str, role: str) -> dict[str, Any] | None:
    if role not in {"member", "editor", "admin"}:
        raise ValueError("角色必须为 member / editor / admin")
    with _db(commit=True) as conn:
        conn.execute("UPDATE users SET role=?, updated_at=? WHERE id=?", (role, _utc(), user_id))
        row = conn.execute("SELECT id, email, name, role, created_at, updated_at FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------- Sessions & Messages (user-scoped!)


def _session_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["pinned"] = bool(item.get("pinned", 0))
    item["archived"] = bool(item.get("archived", 0))
    return item


def _msg_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tools"] = _parse_json(item.pop("tools_json", "[]"), [])
    item["attachments"] = _parse_json(item.pop("attachments_json", "[]"), [])
    item["citations"] = _parse_json(item.pop("citations_json", "[]"), [])
    return item


def list_sessions(user_id: str, limit: int = 100, *, query: str = "", include_archived: bool = False) -> list[dict[str, Any]]:
    clauses, params = ["user_id = ?"], [user_id]
    if not include_archived:
        clauses.append("archived = 0")
    if query.strip():
        clauses.append("(title LIKE ? OR summary LIKE ?)")
        like = f"%{query.strip()}%"
        params.extend([like, like])
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT * FROM sessions WHERE {' AND '.join(clauses)} ORDER BY pinned DESC, updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [_session_row(r) for r in rows]


def create_session(user_id: str, title: str = "新营销任务", *, provider: str = "auto") -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO sessions(id, user_id, title, summary, pinned, archived, provider, created_at, updated_at) VALUES (?,?,?,?,0,0,?,?,?)",
            (sid, user_id, title.strip() or "新营销任务", "", provider.strip() or "auto", now, now),
        )
        return _session_row(conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())


def get_session(user_id: str, session_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id=? AND user_id=?", (session_id, user_id)).fetchone()
        return _session_row(row) if row else None


def update_session(user_id: str, session_id: str, **fields: Any) -> dict[str, Any] | None:
    mapping = {
        "title": ("title", lambda v: str(v or "").strip() or "新营销任务"),
        "summary": ("summary", lambda v: str(v or "")),
        "pinned": ("pinned", lambda v: 1 if v else 0),
        "archived": ("archived", lambda v: 1 if v else 0),
        "provider": ("provider", lambda v: str(v or "").strip() or "auto"),
    }
    updates, params = [], []
    for k, v in fields.items():
        if k in mapping and v is not None:
            col, conv = mapping[k]
            updates.append(f"{col}=?")
            params.append(conv(v))
    if not updates:
        return get_session(user_id, session_id)
    updates.append("updated_at=?")
    params.extend([_utc(), session_id, user_id])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE sessions SET {', '.join(updates)} WHERE id=? AND user_id=?", params)
        row = conn.execute("SELECT * FROM sessions WHERE id=? AND user_id=?", (session_id, user_id)).fetchone()
        return _session_row(row) if row else None


def delete_session(user_id: str, session_id: str) -> bool:
    with _db(commit=True) as conn:
        if not conn.execute("SELECT 1 FROM sessions WHERE id=? AND user_id=?", (session_id, user_id)).fetchone():
            return False
        conn.execute("DELETE FROM messages WHERE session_id=? AND user_id=?", (session_id, user_id))
        conn.execute("DELETE FROM runs WHERE session_id=? AND user_id=?", (session_id, user_id))
        conn.execute("DELETE FROM sessions WHERE id=? AND user_id=?", (session_id, user_id))
        return True


def pop_trailing_assistants(user_id: str, session_id: str) -> list[dict[str, Any]]:
    removed = []
    with _db(commit=True) as conn:
        while True:
            row = conn.execute(
                "SELECT * FROM messages WHERE session_id=? AND user_id=? ORDER BY created_at DESC LIMIT 1",
                (session_id, user_id),
            ).fetchone()
            if not row or row["role"] != "assistant":
                break
            item = _msg_row(row)
            conn.execute("DELETE FROM messages WHERE id=? AND user_id=?", (item["id"], user_id))
            removed.append(item)
        if removed:
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=? AND user_id=?", (_utc(), session_id, user_id))
    return removed


def list_messages(user_id: str, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE session_id=? AND user_id=? ORDER BY created_at ASC LIMIT ?",
            (session_id, user_id, max(1, min(500, limit))),
        ).fetchall()
        return [_msg_row(r) for r in rows]


def add_message(
    user_id: str, session_id: str, role: str, content: str,
    thinking: str = "", tools: list[dict] | None = None, attachments: list[dict] | None = None, citations: list[dict] | None = None,
) -> dict[str, Any]:
    now = _utc()
    mid = str(uuid.uuid4())
    tool_list = [t for t in (tools or []) if isinstance(t, dict)]
    att_list = [a for a in (attachments or []) if isinstance(a, dict)]
    cit_list = [c for c in (citations or []) if isinstance(c, dict)]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO messages(id, session_id, user_id, role, content, thinking, tools_json, attachments_json, citations_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (mid, session_id, user_id, role, content, thinking or "",
             json.dumps(tool_list, ensure_ascii=False), json.dumps(att_list, ensure_ascii=False),
             json.dumps(cit_list, ensure_ascii=False), now),
        )
        title_touch = content.strip().replace("\n", " ")[:28]
        if role == "user" and title_touch:
            conn.execute(
                "UPDATE sessions SET updated_at=?, title=CASE WHEN title='新营销任务' THEN ? ELSE title END WHERE id=? AND user_id=?",
                (_utc(), title_touch, session_id, user_id),
            )
        else:
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=? AND user_id=?", (_utc(), session_id, user_id))
    return {"id": mid, "session_id": session_id, "user_id": user_id, "role": role, "content": content, "thinking": thinking or "", "tools": tool_list, "attachments": att_list, "citations": cit_list, "created_at": now}


def create_run(user_id: str, session_id: str, provider: str, model: str) -> str:
    rid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO runs(id, session_id, user_id, status, provider, model, created_at) VALUES (?,?,?,?,?,?,?)",
            (rid, session_id, user_id, "running", provider, model, _utc()),
        )
    return rid


def get_run(user_id: str, run_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=? AND user_id=?", (run_id, user_id)).fetchone()
        return dict(row) if row else None


def finish_run(run_id: str, status: str, duration_ms: int | None = None, error: str = "") -> None:
    with _db(commit=True) as conn:
        conn.execute("UPDATE runs SET status=?, duration_ms=?, error=? WHERE id=?", (status, duration_ms, error[:500], run_id))


def session_message_counts(user_id: str, session_ids: list[str]) -> dict[str, int]:
    if not session_ids:
        return {}
    with _db() as conn:
        qm = ",".join("?" for _ in session_ids)
        rows = conn.execute(
            f"SELECT session_id, COUNT(*) AS n FROM messages WHERE user_id=? AND session_id IN ({qm}) GROUP BY session_id",
            [user_id, *session_ids],
        ).fetchall()
        return {r["session_id"]: int(r["n"]) for r in rows}


# ---------------------------------------------------------------- Memory (strict user namespace!)


def list_memory(user_id: str, limit: int = 80, *, query: str = "", kind: str = "") -> list[dict[str, Any]]:
    clauses, params = ["user_id = ?"], [user_id]
    if kind.strip():
        clauses.append("kind = ?")
        params.append(kind.strip())
    if query.strip():
        clauses.append("content LIKE ?")
        params.append(f"%{query.strip()}%")
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT id, user_id, kind, content, created_at, updated_at FROM memory WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_memory(user_id: str, content: str, kind: str = "note") -> dict[str, Any]:
    cleaned = content.strip()
    now = _utc()
    with _db(commit=True) as conn:
        existing = conn.execute("SELECT * FROM memory WHERE user_id=? AND content=?", (user_id, cleaned)).fetchone()
        if existing:
            conn.execute("UPDATE memory SET kind=?, updated_at=? WHERE id=?", (kind, now, existing["id"]))
            return {**dict(existing), "kind": kind, "updated_at": now}
        item = {"id": str(uuid.uuid4()), "user_id": user_id, "kind": kind, "content": cleaned, "created_at": now, "updated_at": now}
        conn.execute("INSERT INTO memory(id, user_id, kind, content, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                     (item["id"], user_id, kind, cleaned, now, now))
        return item


def delete_memory(user_id: str, memory_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM memory WHERE id=? AND user_id=?", (memory_id, user_id)).rowcount > 0


# ---------------------------------------------------------------- Knowledge & Competitors (shared team assets)


def _knowledge_row(r: sqlite3.Row) -> dict[str, Any]:
    item = dict(r)
    item["tags"] = _parse_json(item.pop("tags_json", "[]"), [])
    return item


def list_knowledge(*, status: str = "", category: str = "", query: str = "", limit: int = 100) -> list[dict[str, Any]]:
    clauses, params = [], []
    if status.strip():
        clauses.append("status = ?")
        params.append(status.strip())
    if category.strip():
        clauses.append("category = ?")
        params.append(category.strip())
    if query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(title LIKE ? OR content LIKE ? OR tags_json LIKE ?)")
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(300, limit)))
    with _db() as conn:
        rows = conn.execute(f"SELECT * FROM knowledge_items {where} ORDER BY updated_at DESC LIMIT ?", params).fetchall()
        return [_knowledge_row(r) for r in rows]


def create_knowledge(title: str, content: str, *, category: str = "methodology", source: str = "", tags: list[str] | None = None, status: str = "draft", author_id: str = "", approved_by: str = "") -> dict[str, Any]:
    now = _utc()
    kid = str(uuid.uuid4())
    tag_list = [str(t).strip() for t in (tags or []) if str(t).strip()][:12]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO knowledge_items(id, category, title, content, source, tags_json, status, author_id, approved_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (kid, category.strip() or "methodology", title.strip(), content.strip(), source.strip(),
             json.dumps(tag_list, ensure_ascii=False), status, author_id, approved_by, now, now),
        )
        return _knowledge_row(conn.execute("SELECT * FROM knowledge_items WHERE id=?", (kid,)).fetchone())


def update_knowledge(kid: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {"category", "title", "content", "source", "status", "approved_by"}
    updates, params = [], []
    for k, v in fields.items():
        if k in allowed and v is not None:
            updates.append(f"{k}=?")
            params.append(str(v).strip())
        elif k == "tags" and isinstance(v, list):
            updates.append("tags_json=?")
            params.append(json.dumps([str(t).strip() for t in v if str(t).strip()][:12], ensure_ascii=False))
    if not updates:
        return None
    updates.append("updated_at=?")
    params.extend([_utc(), kid])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE knowledge_items SET {', '.join(updates)} WHERE id=?", params)
        row = conn.execute("SELECT * FROM knowledge_items WHERE id=?", (kid,)).fetchone()
        return _knowledge_row(row) if row else None


def delete_knowledge(kid: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM knowledge_items WHERE id=?", (kid,)).rowcount > 0


def list_competitors() -> list[dict[str, Any]]:
    with _db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM competitors ORDER BY updated_at DESC").fetchall()]


def upsert_competitor(name: str, **fields: Any) -> dict[str, Any]:
    clean = name.strip()
    now = _utc()
    vals = {k: str(fields.get(k) or "").strip() for k in ("category", "website", "positioning", "strengths", "weaknesses", "watch_points")}
    with _db(commit=True) as conn:
        existing = conn.execute("SELECT id FROM competitors WHERE name=?", (clean,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE competitors SET category=?, website=?, positioning=?, strengths=?, weaknesses=?, watch_points=?, updated_at=? WHERE id=?",
                (vals["category"], vals["website"], vals["positioning"], vals["strengths"], vals["weaknesses"], vals["watch_points"], now, existing["id"]),
            )
            return dict(conn.execute("SELECT * FROM competitors WHERE id=?", (existing["id"],)).fetchone())
        cid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO competitors(id, name, category, website, positioning, strengths, weaknesses, watch_points, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (cid, clean, vals["category"], vals["website"], vals["positioning"], vals["strengths"], vals["weaknesses"], vals["watch_points"], now),
        )
        return dict(conn.execute("SELECT * FROM competitors WHERE id=?", (cid,)).fetchone())


def delete_competitor(cid: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM competitors WHERE id=?", (cid,)).rowcount > 0


# ---------------------------------------------------------------- Sources & Intel Pipeline


def _source_row(r: sqlite3.Row) -> dict[str, Any]:
    item = dict(r)
    item["enabled"] = bool(item.get("enabled", 1))
    item["keywords"] = _parse_json(item.pop("keywords_json", "[]"), [])
    return item


def list_sources() -> list[dict[str, Any]]:
    with _db() as conn:
        return [_source_row(r) for r in conn.execute("SELECT * FROM sources ORDER BY created_at DESC").fetchall()]


def create_source(name: str, url: str, *, kind: str = "rss", keywords: list[str] | None = None) -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    kws = [str(k).strip() for k in (keywords or []) if str(k).strip()][:20]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO sources(id, name, kind, url, keywords_json, enabled, health, created_at) VALUES (?,?,?,?,?,1,'unknown',?)",
            (sid, name.strip(), kind.strip() or "rss", url.strip(), json.dumps(kws, ensure_ascii=False), now),
        )
        return _source_row(conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone())


def update_source(sid: str, **fields: Any) -> dict[str, Any] | None:
    updates, params = [], []
    for k in ("name", "kind", "url", "health", "last_ok_at", "last_error"):
        if k in fields and fields[k] is not None:
            updates.append(f"{k}=?")
            params.append(str(fields[k]))
    if "enabled" in fields and fields["enabled"] is not None:
        updates.append("enabled=?")
        params.append(1 if fields["enabled"] else 0)
    if "keywords" in fields and isinstance(fields["keywords"], list):
        updates.append("keywords_json=?")
        params.append(json.dumps([str(x).strip() for x in fields["keywords"] if str(x).strip()], ensure_ascii=False))
    if not updates:
        return None
    params.append(sid)
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE sources SET {', '.join(updates)} WHERE id=?", params)
        row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
        return _source_row(row) if row else None


def delete_source(sid: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM sources WHERE id=?", (sid,)).rowcount > 0


def insert_intel_item(title: str, content: str, content_hash: str, *, source_id: str = "", source_name: str = "", url: str = "", published_at: str = "") -> dict[str, Any] | None:
    now = _utc()
    iid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        if conn.execute("SELECT 1 FROM intel_items WHERE content_hash=?", (content_hash,)).fetchone():
            return None
        conn.execute(
            "INSERT INTO intel_items(id, source_id, source_name, title, url, content, content_hash, published_at, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (iid, source_id, source_name, title.strip(), url.strip(), content.strip(), content_hash, published_at, now),
        )
        return dict(conn.execute("SELECT * FROM intel_items WHERE id=?", (iid,)).fetchone())


def create_intel_insight(
    intel_id: str, *, relevance_score: int, severity: str, summary: str, so_what: str,
    actions: list[str], citations: list[dict], gate_status: str, gate_report: dict, review_status: str,
) -> dict[str, Any]:
    now = _utc()
    nid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO intel_insights(id, intel_id, relevance_score, severity, summary, so_what, actions_json, citations_json, gate_status, gate_report_json, review_status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (nid, intel_id, int(relevance_score), severity, summary, so_what,
             json.dumps(actions, ensure_ascii=False), json.dumps(citations, ensure_ascii=False),
             gate_status, json.dumps(gate_report, ensure_ascii=False), review_status, now),
        )
    return get_intel_insight(nid)  # type: ignore[return-value]


def _insight_row(r: sqlite3.Row) -> dict[str, Any]:
    item = dict(r)
    item["actions"] = _parse_json(item.pop("actions_json", "[]"), [])
    item["citations"] = _parse_json(item.pop("citations_json", "[]"), [])
    item["gate_report"] = _parse_json(item.pop("gate_report_json", "{}"), {})
    return item


def get_intel_insight(insight_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT ins.*, it.title AS item_title, it.url AS item_url, it.source_name AS source_name, it.fetched_at AS fetched_at "
            "FROM intel_insights ins JOIN intel_items it ON it.id = ins.intel_id WHERE ins.id=?",
            (insight_id,),
        ).fetchone()
        return _insight_row(row) if row else None


def list_intel_insights(*, review_status: str = "", severity: str = "", query: str = "", limit: int = 80) -> list[dict[str, Any]]:
    clauses, params = [], []
    if review_status.strip():
        clauses.append("ins.review_status = ?")
        params.append(review_status.strip())
    if severity.strip():
        clauses.append("ins.severity = ?")
        params.append(severity.strip())
    if query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(it.title LIKE ? OR ins.summary LIKE ? OR ins.so_what LIKE ?)")
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(200, limit)))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT ins.*, it.title AS item_title, it.url AS item_url, it.source_name AS source_name, it.fetched_at AS fetched_at "
            f"FROM intel_insights ins JOIN intel_items it ON it.id = ins.intel_id {where} ORDER BY ins.created_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [_insight_row(r) for r in rows]


def update_intel_review(insight_id: str, review_status: str) -> dict[str, Any] | None:
    if review_status not in {"published", "pending_review", "rejected"}:
        raise ValueError("无效的审核状态")
    with _db(commit=True) as conn:
        conn.execute("UPDATE intel_insights SET review_status=? WHERE id=?", (review_status, insight_id))
    return get_intel_insight(insight_id)


# ---------------------------------------------------------------- Schedules & Inbox (user-scoped!)


def list_schedules(user_id: str | None = None) -> list[dict[str, Any]]:
    with _db() as conn:
        if user_id:
            rows = conn.execute("SELECT * FROM schedules WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM schedules ORDER BY created_at DESC").fetchall()
        return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]


def get_schedule(schedule_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    with _db() as conn:
        if user_id:
            row = conn.execute("SELECT * FROM schedules WHERE id=? AND user_id=?", (schedule_id, user_id)).fetchone()
        else:
            row = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
        return {**dict(row), "enabled": bool(row["enabled"])} if row else None


def create_schedule(
    user_id: str, title: str, prompt: str, *, job_type: str = "chat", provider: str = "auto",
    interval_minutes: int = 0, daily_time: str = "", enabled: bool = True, next_run_at: str = "",
) -> dict[str, Any]:
    now = _utc()
    sid = str(uuid.uuid4())
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO schedules(id, user_id, title, prompt, job_type, provider, interval_minutes, daily_time, enabled, next_run_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, user_id, title.strip(), prompt.strip(), job_type.strip() or "chat", provider.strip() or "auto",
             max(0, int(interval_minutes or 0)), daily_time.strip(), 1 if enabled else 0, next_run_at, now, now),
        )
        return {**dict(conn.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()), "enabled": enabled}


def update_schedule(schedule_id: str, user_id: str | None = None, **fields: Any) -> dict[str, Any] | None:
    allowed = {"title", "prompt", "job_type", "provider", "interval_minutes", "daily_time", "enabled", "last_run_at", "next_run_at", "last_status", "session_id"}
    updates, params = [], []
    for k, v in fields.items():
        if k in allowed and v is not None:
            updates.append(f"{k}=?")
            params.append((1 if v else 0) if k == "enabled" else v)
    if not updates:
        return get_schedule(schedule_id, user_id)
    updates.append("updated_at=?")
    params.append(_utc())
    where = "WHERE id=? AND user_id=?" if user_id else "WHERE id=?"
    params.extend([schedule_id, user_id] if user_id else [schedule_id])
    with _db(commit=True) as conn:
        conn.execute(f"UPDATE schedules SET {', '.join(updates)} {where}", params)
    return get_schedule(schedule_id, user_id)


def delete_schedule(user_id: str, schedule_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM schedules WHERE id=? AND user_id=?", (schedule_id, user_id)).rowcount > 0


def list_inbox(user_id: str, limit: int = 80) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM inbox_items WHERE user_id=? ORDER BY created_at DESC LIMIT ?", (user_id, max(1, min(200, limit)))).fetchall()
        return [{**dict(r), "unread": bool(r["unread"]), "citations": _parse_json(r["citations_json"], [])} for r in rows]


def create_inbox_item(user_id: str, title: str, content: str, *, kind: str = "report", summary: str = "", schedule_id: str = "", session_id: str = "", citations: list[dict] | None = None) -> dict[str, Any]:
    now = _utc()
    iid = str(uuid.uuid4())
    short = summary.strip() or content.strip().replace("\n", " ")[:180]
    cits = [c for c in (citations or []) if isinstance(c, dict)]
    with _db(commit=True) as conn:
        conn.execute(
            "INSERT INTO inbox_items(id, user_id, kind, schedule_id, session_id, title, summary, content, citations_json, unread, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,?)",
            (iid, user_id, kind, schedule_id, session_id, title.strip(), short, content, json.dumps(cits, ensure_ascii=False), now),
        )
        row = conn.execute("SELECT * FROM inbox_items WHERE id=?", (iid,)).fetchone()
        return {**dict(row), "unread": True, "citations": cits}


def mark_inbox_read(user_id: str, item_id: str, unread: bool = False) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("UPDATE inbox_items SET unread=? WHERE id=? AND user_id=?", (1 if unread else 0, item_id, user_id)).rowcount > 0


def delete_inbox_item(user_id: str, item_id: str) -> bool:
    with _db(commit=True) as conn:
        return conn.execute("DELETE FROM inbox_items WHERE id=? AND user_id=?", (item_id, user_id)).rowcount > 0
