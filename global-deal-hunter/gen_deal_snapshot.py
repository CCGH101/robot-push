# -*- coding: utf-8 -*-
"""Generate static snapshot page for GLOBAL DEAL HUNTER from live board data (2026-11-18 23:16 CST run)."""
import json, html

DEALS = [
{"id":1,"category":"ai","dealType":"trial","title":"Google AI Pro 学生免费 12 个月","summary":"符合条件的在校大学生通过 SheerID 验证，可免费使用 Google AI Pro（Gemini）12 个月，含 NotebookLM 高级功能与大容量存储。","valueText":"免费 12 个月（约 $240 价值）","valueUsd":240,"conditions":"年满 18 岁的在校大学生，需 SheerID 学生身份验证；加拿大、香港、澳门等 6 个国家/地区除外；到期后按 $19.99/月续费，需及时取消。","regions":"美国（其他多数国家为 AI Plus 方案）","startDate":None,"endDate":"2026-12-31","steps":"打开 Google 学生优惠页 → SheerID 验证学生身份 → 领取并在 2026-12-31 前兑换。","officialUrl":"","sourceName":"izzedo.chat","sourceUrl":"https://www.izzedo.chat/blog/ai-student-discounts","verification":"pending","risk":""},
{"id":2,"category":"ai","dealType":"free","title":"GitHub Copilot 学生免费","summary":"通过 GitHub Student Developer Pack 验证的学生可免费使用 GitHub Copilot（原价约 $10/月）。","valueText":"$10/月套餐免费","valueUsd":None,"conditions":"需为在校学生并通过 GitHub Education 验证，每年需重新验证。","regions":"全球","startDate":None,"endDate":None,"steps":"申请 GitHub Student Developer Pack → 验证学生身份 → 在 Copilot 页面领取学生权益。","officialUrl":"","sourceName":"vibecoderjournal.com","sourceUrl":"https://vibecoderjournal.com/ai-student-discounts-2026/","verification":"pending","risk":""},
{"id":3,"category":"crypto","dealType":"discount","title":"币安新用户迎新奖励 最高 $100 手续费抵扣券","summary":"币安新用户完成身份验证并完成新手任务，可获得最高 100 美元的交易手续费抵扣券。","valueText":"最高 $100 手续费抵扣券","valueUsd":100,"conditions":"仅限新用户，需完成 KYC 与 Rewards Hub 中的新手任务；抵扣券非现金，仅抵扣现货交易手续费；美国、英国、欧盟等地区不可用。","regions":"全球（部分国家/地区除外）","startDate":None,"endDate":None,"steps":"注册币安账号 → 完成身份验证 → 在 App 的 Rewards Hub 查看并完成新手任务 → 领取抵扣券。","officialUrl":"","sourceName":"tradegid.com","sourceUrl":"http://tradegid.com/en/exchanges/binance/referral-code/","verification":"pending","risk":"加密货币交易风险高，抵扣券不可提现，参与前请确认所在地区合规且了解合约/杠杆风险。"},
{"id":4,"category":"crypto","dealType":"invite","title":"币安印度专属推荐节 瓜分 8000 USDT 与 iPhone 18 Pro","summary":"币安印度专属推荐节：推荐人排名奖励与新用户奖励各 4000 USDT 奖池，榜首可得 iPhone 18 Pro 或 1500 USDT。","valueText":"奖池 8000 USDT，新用户每人最高 2 USDT","valueUsd":None,"conditions":"仅限印度用户；新用户须经参与活动的推荐人注册、完成身份验证、充值至少 20 美元等值并累计交易至少 50 美元等值。","regions":"印度","startDate":"2026-11-17","endDate":"2026-12-17","steps":"经推荐链接注册币安 → 完成身份验证 → 充值 ≥20 美元等值 → 累计交易 ≥50 美元等值 → 活动结束后 14 天内发放奖励。","officialUrl":"https://www.binance.com/en-JP/square/post/11-17-2026-binance-will-launch-india-exclusive-referral-festival-with-usdt-rewards-and-an-iphone-18-pro-389239901445093","sourceName":"Binance Square","sourceUrl":"https://www.binance.com/en-JP/square/post/11-17-2026-binance-will-launch-india-exclusive-referral-festival-with-usdt-rewards-and-an-iphone-18-pro-389239901445093","verification":"verified","risk":"加密货币价格波动大，奖励为代币券形式，须完成风控审核后发放。"},
{"id":5,"category":"crypto","dealType":"deposit","title":"Coinbase 新用户奖励 最高 $200 比特币","summary":"美国新用户在 Coinbase 开户并完成首笔交易，可获得最高 200 美元的比特币奖励。","valueText":"最高 $200 BTC","valueUsd":200,"conditions":"仅限美国新用户，需完成 KYC 并完成首笔交易；具体金额因地区与活动而异，以注册页显示为准。","regions":"美国","startDate":None,"endDate":None,"steps":"注册 Coinbase 账号 → 完成身份验证 → 完成首笔购买/交易 → 领取奖励。","officialUrl":"","sourceName":"The College Investor","sourceUrl":"https://thecollegeinvestor.com/37016/best-crypto-bonus-offers/","verification":"pending","risk":"加密货币价格波动剧烈，奖励以加密资产发放，价值可能缩水，切勿为拿奖励而超额投入。"},
{"id":6,"category":"crypto","dealType":"volume","title":"Gate ETF 回归有礼 首单领 10 USDT，最高叠加 120 USDT","summary":"Gate ETF 回归活动：符合条件的回归用户首笔 ETF 交易满 100 USDT 领 10 USDT，累计交易量达标还可瓜分奖池，单人最高 100 USDT。","valueText":"最高叠加 120 USDT","valueUsd":120,"conditions":"仅限曾进行过 ETF 交易且参与时已超过 7 天未进行 ETF 交易的用户；首单奖励限前 1000 名，先到先得。","regions":"全球（以 Gate 活动页为准）","startDate":"2026-11-16","endDate":"2026-11-23","steps":"登录 Gate 账号 → 进入 ETF 回归活动页报名 → 完成首笔 ≥100 USDT 的 ETF 交易 → 按累计交易量领取后续奖励。","officialUrl":"","sourceName":"gatezc.com","sourceUrl":"https://www.gatezc.com/1638.html","verification":"pending","risk":"ETF/合约类交易有亏损风险，奖励发放以官方活动页规则为准，先到先得，奖池发完即止。"},
{"id":7,"category":"ucard","dealType":"discount","title":"Bitunix Card 新用户 8% 返现（30 天，上限 5 USDT）","summary":"2026 年 11 月 1 日起首次激活 Bitunix Card 的用户，激活后 30 天内符合条件的消费可享 8% 返现，每人上限 5 USDT。","valueText":"8% 返现，上限 5 USDT","valueUsd":5,"conditions":"仅限 2026-11-01 起首次激活 Bitunix Card 的用户；返现仅适用于符合 Bitunix Card 返现规则的交易。","regions":"全球（以官方条款为准）","startDate":"2026-11-01","endDate":None,"steps":"注册 Bitunix 账号 → 首次激活 Bitunix Card → 在激活后 30 天内使用该卡消费 → 返现按官方规则发放。","officialUrl":"https://www.bitunix.com/hub/helpcenter/article/terms-and-conditions-for-the-8-percent-cashback-promotion-for-new-user-registration?id=311","sourceName":"Bitunix 官方帮助中心","sourceUrl":"https://www.bitunix.com/hub/helpcenter/article/terms-and-conditions-for-the-8-percent-cashback-promotion-for-new-user-registration?id=311","verification":"verified","risk":"返现上限仅 5 USDT，且仅限合规交易；加密卡充值与消费涉及汇率与手续费，请先读清官方条款。"},
{"id":8,"category":"ucard","dealType":"discount","title":"OKX Card USDG 消费返现 2%–10%","summary":"OKX Card 绑定 OKX Pay 余额，使用 USDG 稳定币消费可获返现：普通用户 2%，VIP 4 及以上最高 10%。","valueText":"返现 2%–10%","valueUsd":None,"conditions":"仅使用 USDG 付款的消费有返现，USDT/USDC 等不参与；普通用户每月返现上限 5 美元，VIP 上限更高；需完成身份验证。","regions":"台湾及 OKX Card 开放地区","startDate":None,"endDate":None,"steps":"在 OKX App 完成身份验证 → 进入 Pay 页面 4 步开卡 → 将 USDT 兑换为 USDG 并充值到 Pay → 使用 USDG 消费获返现。","officialUrl":"","sourceName":"balloonconan.com","sourceUrl":"https://www.balloonconan.com/blog/okx-card","verification":"pending","risk":"返现以 USDG 发放且有月上限，ATM 提款、缴税等消费无返现；地区与额度以官方 FAQ 为准。"},
{"id":9,"category":"ucard","dealType":"discount","title":"Bybit Card 新用户前 30 天最高 10% 回馈","summary":"Bybit Card 一般消费返现 2% 起，新用户前 30 天最高 10% 回馈；VIP/Tier3 以上部分 AI 订阅可享 100% 返还。","valueText":"新用户前 30 天最高 10% 回馈","valueUsd":None,"conditions":"2026-10-05 起仅加密货币支付的交易计入返现，法币余额支付不计；订阅 100% 返还需 VIP 或 Tier3 以上；官方条款将中国大陆列为排除地区。","regions":"全球（中国大陆除外，依官方条款）","startDate":None,"endDate":None,"steps":"注册并完成 Bybit KYC → 在 App 申请 Bybit Card → 绑定 Apple Pay/Google Pay → 使用加密货币余额消费。","officialUrl":"","sourceName":"kkinvesting.io","sourceUrl":"https://kkinvesting.io/zh/posts/best-crypto-cards-china/","verification":"pending","risk":"官方条款排除中国大陆用户，政策随时可能收紧；返现规则与等级以 Bybit 官方页面为准。"},
{"id":10,"category":"ucard","dealType":"discount","title":"Hyperbeat Pay 虚拟 Visa 卡 新用户 $15 奖励 + 0.2%–1% 返现","summary":"Hyperbeat Pay 免费虚拟 Visa 卡，日常消费返现 0.2%–1%（以 WHYPE 发放）；使用邀请码完成 KYC 并完成 3 笔交易可得 $15 迎新奖励。","valueText":"$15 迎新奖励","valueUsd":15,"conditions":"需完成 KYC 并完成 3 笔卡交易；未注明最低消费金额与完成期限；高额返现档需 Hyperliquid 大额交易量。","regions":"全球（以 App 内显示为准）","startDate":None,"endDate":None,"steps":"注册 Hyperbeat 账号 → 完成 KYC → 领取免费虚拟 Visa 卡 → 完成 3 笔交易 → 领取 $15 奖励。","officialUrl":"","sourceName":"spendnode.io","sourceUrl":"https://www.spendnode.io/crypto-cards/hyperbeat/","verification":"pending","risk":"返现以 WHYPE 代币发放，价格会波动；卡为自托管钱包产品，充值前请确认官方渠道与费用。"},
{"id":11,"category":"bank","dealType":"deposit","title":"Wells Fargo Everyday Checking 开户奖励 $325","summary":"新客户开立 Wells Fargo Everyday Checking 账户，90 天内收到至少 $1000 合格电子存款，可获 $325 奖励。","valueText":"$325 开户奖励","valueUsd":325,"conditions":"仅限新客户；过去 12 个月内领过 Wells Fargo 支票开户奖励者除外；需在开户时使用优惠码。","regions":"美国","startDate":None,"endDate":"2027-01-13","steps":"通过优惠页面获取优惠码 → 开立 Everyday Checking → 90 天内收到 $1000 以上合格电子存款 → 达标后 30 天内发放。","officialUrl":"","sourceName":"crediful.com","sourceUrl":"https://www.crediful.com/best-bank-bonuses-and-promotions/","verification":"pending","risk":"奖励按利息收入计税；账户月费 $15（可按条件免除），开户前请以银行官方条款为准。"},
{"id":12,"category":"bank","dealType":"deposit","title":"HSBC Premier Checking 开户奖励最高 $3000","summary":"HSBC Premier Checking 新客户存入 $50000–$500000 可获 $1000–$3000 开户奖励，存入越多奖励越高。","valueText":"最高 $3000 开户奖励","valueUsd":3000,"conditions":"需在 30 天内存入 $50000–$500000 新资金并保持 3 个完整自然月；最低档存 $50000 获 $1000。","regions":"美国","startDate":None,"endDate":"2026-12-31","steps":"开立 HSBC Premier Checking → 30 天内存入相应新资金 → 保持 3 个完整自然月 → 按档位领取奖励。","officialUrl":"","sourceName":"uscreditcards101.com","sourceUrl":"https://www.uscreditcards101.com/zh/cn/article/best-bank-bonus/","verification":"pending","risk":"大额资金需锁定数月，提前取出可能失去奖励资格；奖励按利息收入计税，请以 HSBC 官方条款为准。"},
{"id":13,"category":"vps","dealType":"free","title":"Google Cloud $300 试用金 90 天 + e2-micro 永久免费","summary":"Google Cloud 新用户可获 $300 试用金（90 天内使用），另有 e2-micro 实例等 Always Free 额度可长期免费使用。","valueText":"$300 试用金","valueUsd":300,"conditions":"仅限从未付费的账号；需绑定信用卡；试用期内无 GPU、部分服务与额度提升受限，挖矿被禁止。","regions":"全球","startDate":None,"endDate":None,"steps":"注册 Google Cloud 账号 → 领取 $300 试用金 → 在 90 天内使用；试用结束后可继续使用 Always Free 的 e2-micro。","officialUrl":"","sourceName":"klymentiev.com","sourceUrl":"https://klymentiev.com/blog/free-vps","verification":"pending","risk":""},
{"id":14,"category":"vps","dealType":"trial","title":"AWS 新账户最高 $200 免费额度（6 个月）","summary":"AWS 新账户可获得最高 $200 使用额度（注册时 $100，完成引导步骤再得最高 $100），6 个月内可用于多数服务，另有长期免费服务。","valueText":"最高 $200 免费额度","valueUsd":200,"conditions":"仅限 2025-07-15 后创建的新账号；需信用卡验证；额度用完或 6 个月到期后，超出部分按量计费。","regions":"全球","startDate":None,"endDate":None,"steps":"注册 AWS 新账号 → 领取 $100 额度 → 完成 5 项引导任务再领最高 $100 → 6 个月内使用。","officialUrl":"","sourceName":"spca.education","sourceUrl":"https://spca.education/2026-free-cloud-credits-list-aws-azure-gcp-more/","verification":"pending","risk":""},
{"id":15,"category":"software","dealType":"discount","title":"ProWritingAid 黑五 5 折：年付与终身版半价","summary":"ProWritingAid 黑五期间年付与终身 Premium 套餐 5 折优惠，无需优惠码。","valueText":"年付与终身版 5 折","valueUsd":None,"conditions":"黑五限时优惠，11 月 16 日开始；具体价格与续费规则以官网结账页为准。","regions":"全球","startDate":None,"endDate":"2026-12-04","steps":"打开 ProWritingAid 官网 → 选择年付或终身 Premium 套餐 → 在 2026-12-04 前结账。","officialUrl":"","sourceName":"evendeals.com","sourceUrl":"https://www.evendeals.com/blog/saas-black-friday-deals","verification":"pending","risk":""},
{"id":16,"category":"software","dealType":"trial","title":"ThriveCart 黑五 $0 试用 30 天，终身版 $495","summary":"ThriveCart 黑五活动：今天 $0 试用 30 天，附赠价值 $4420 的培训奖励，并报销首 $5000 销售额的 Stripe 手续费；另有 $495 一次性终身版。","valueText":"$0 试用 30 天，终身版 $495","valueUsd":None,"conditions":"需在 2026-12-02 前激活；试用后 Standard 版 $47/月或 $444/年，Pro+ 版 $87/月或 $804/年；手续费报销仅限 2027-01-31 前产生的销售额。","regions":"全球","startDate":None,"endDate":"2026-12-02","steps":"打开 ThriveCart 黑五活动页 → 选择 Standard 或 Pro+ 方案 → $0 开通 30 天试用 → 试用结束前决定是否续费或购买终身版。","officialUrl":"","sourceName":"trydiscountcoupons.com","sourceUrl":"https://trydiscountcoupons.com/coupon/thrivecart-black-friday/","verification":"pending","risk":""},
{"id":17,"category":"software","dealType":"free","title":"Mealify 2.0 限时免费领终身 Premium","summary":"饮食记录 App Mealify 2.0 限时优惠：首次打开 App 完成引导，在最后一页选择显示为 $0.00 的终身 Premium 方案即可免费解锁全部高级功能。","valueText":"终身 Premium 免费（$0）","valueUsd":None,"conditions":"仅限首次打开 App 后的 24 小时内；引导页价格若不再显示 $0.00 即代表优惠已结束；仅 iOS。","regions":"全球（iOS App Store）","startDate":None,"endDate":None,"steps":"从 iOS App Store 下载 Mealify 2.0 → 首次打开并完成引导设置 → 在最后一页选择 $0.00 终身 Premium → 确认价格为 $0 后领取。","officialUrl":"","sourceName":"thethingstech.com","sourceUrl":"https://thethingstech.com/blog/p/mealify-2-0-lifetime-premium-free-2026-11-13","verification":"pending","risk":""},
]

CAT = {"ai":"AI 工具","crypto":"Crypto","ucard":"U 卡","bank":"海外银行","vps":"VPS · 云服务","software":"软件服务","other":"其他"}
DTYPE = {"free":"真正免费","trial":"免费试用","discount":"折扣 / 返现","invite":"需邀请","deposit":"需充值 / 存款","volume":"需交易量"}
SNAPSHOT_TIME = "2026-11-18 23:16 CST"
STATS = {"active":17,"total":4505,"pending":15,"endingSoon":1}

def esc(s):
    return html.escape(s or "", quote=True)

def card(d):
    link = d["officialUrl"] or d["sourceUrl"]
    ver = "已核实" if d["verification"]=="verified" else "待核实"
    dates = ""
    if d["startDate"] or d["endDate"]:
        dates = f'<div class="row"><span class="k">时间</span><span>{esc(d["startDate"] or "—")} 至 {esc(d["endDate"] or "长期")}</span></div>'
    risk = f'<div class="row risk"><span class="k">风险提示</span><span>{esc(d["risk"])}</span></div>' if d["risk"] else ""
    val = f' · 约 ${d["valueUsd"]:,}' if d["valueUsd"] else ""
    return f'''<article class="card" data-cat="{d['category']}" data-val="{d['valueUsd'] or 0}" data-end="{esc(d['endDate'] or '9999')}">
  <div class="badges"><span class="badge cat">{CAT[d['category']]}</span><span class="badge">{DTYPE[d['dealType']]}</span><span class="badge {'ok' if ver=='已核实' else 'warn'}">{ver}</span></div>
  <h3>{esc(d['title'])}</h3>
  <p class="sum">{esc(d['summary'])}</p>
  <div class="value">{esc(d['valueText'])}{val}</div>
  <details><summary>参与条件 · 步骤 · 来源</summary>
    <div class="row"><span class="k">参与条件</span><span>{esc(d['conditions'])}</span></div>
    <div class="row"><span class="k">适用地区</span><span>{esc(d['regions'])}</span></div>
    {dates}
    <div class="row"><span class="k">参与步骤</span><span>{esc(d['steps'])}</span></div>
    {risk}
    <div class="row"><span class="k">信息来源</span><span>{esc(d['sourceName'])} · 最后验证 {SNAPSHOT_TIME}</span></div>
    <a class="go" href="{esc(link)}" target="_blank" rel="noopener">前往活动页 →</a>
  </details>
</article>'''

cards = "\n".join(card(d) for d in DEALS)
tabs = [("all","全部"),("ai","AI 工具"),("crypto","Crypto"),("ucard","U 卡"),("bank","海外银行"),("vps","VPS · 云服务"),("software","软件服务"),("soon","即将截止"),("top","高价值")]
tab_html = "".join(f'<button class="tab{" on" if k=="all" else ""}" data-f="{k}">{v}</button>' for k,v in tabs)

PAGE = f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="light" />
<link rel="icon" href="data:," />
<title>GLOBAL DEAL HUNTER · 全球羊毛情报中心（快照）</title>
<style>
  :root{{--bg:#fffaf5; --surface:#ffffff; --ink:#221407; --ink-2:#7a5a44; --ink-3:#b08a6d; --line:#f3ddcb; --accent:#e85d04; --accent-deep:#c24e02;}}
  *{{box-sizing:border-box}}
  body{{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;}}
  .wrap{{max-width:860px;margin:0 auto;padding:56px 20px 64px}}
  .brand{{font-size:13px;letter-spacing:.3em;color:var(--accent);font-weight:700}}
  h1{{font-family:Georgia,"Times New Roman","Songti SC",serif;font-size:36px;line-height:1.2;margin:16px 0 10px;font-weight:600}}
  .sub{{color:var(--ink-2);font-size:15px;line-height:1.7;margin:0 0 8px}}
  .note{{background:#fff3e6;border:1px solid var(--line);border-radius:10px;padding:12px 16px;font-size:13.5px;color:var(--ink-2);line-height:1.7;margin:20px 0 28px}}
  .stats{{display:flex;gap:12px;flex-wrap:wrap;margin:0 0 28px}}
  .stat{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 18px;min-width:130px}}
  .stat b{{display:block;font-size:24px;color:var(--accent-deep)}}
  .stat span{{font-size:13px;color:var(--ink-2)}}
  .tabs{{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 20px}}
  .tab{{border:1px solid var(--line);background:var(--surface);color:var(--ink-2);border-radius:999px;padding:7px 14px;font-size:14px;cursor:pointer}}
  .tab.on{{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}}
  .card{{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin:0 0 14px}}
  .badges{{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px}}
  .badge{{font-size:12px;padding:2px 9px;border-radius:999px;background:#f7e8d7;color:var(--ink-2)}}
  .badge.cat{{background:var(--accent);color:#fff;font-weight:600}}
  .badge.ok{{background:#e3f2e3;color:#27632a}}
  .badge.warn{{background:#fdf0d5;color:#8a5a00}}
  h3{{margin:0 0 6px;font-size:18px;line-height:1.45}}
  .sum{{margin:0 0 8px;color:var(--ink-2);font-size:14.5px;line-height:1.65}}
  .value{{font-weight:700;color:var(--accent-deep);font-size:15px;margin-bottom:6px}}
  details summary{{cursor:pointer;color:var(--accent-deep);font-size:14px;padding:4px 0}}
  .row{{display:flex;gap:10px;font-size:14px;line-height:1.65;padding:5px 0;border-top:1px dashed var(--line)}}
  .row .k{{flex:0 0 64px;color:var(--ink-3);font-size:13px;padding-top:1px}}
  .row.risk span:last-child{{color:#a33}}
  .go{{display:inline-block;margin-top:10px;color:var(--accent-deep);font-weight:600;text-decoration:none}}
  .empty{{display:none;text-align:center;color:var(--ink-3);padding:32px 0}}
  footer{{margin-top:44px;color:var(--ink-3);font-size:13px;line-height:1.7}}
  a.back{{color:var(--accent-deep);text-decoration:none}}
</style>
</head>
<body>
<main class="wrap">
  <div class="brand">GLOBAL DEAL HUNTER</div>
  <h1>全球羊毛情报中心</h1>
  <p class="sub">全球优惠、免费资源、限时活动与金融服务优惠情报。覆盖 AI 订阅、Crypto、U 卡、海外银行、VPS 及云服务、软件与数字服务。</p>
  <div class="note">📌 这是 <b>{SNAPSHOT_TIME}</b> 的静态快照页：数据来自实时情报系统最近一轮自动采集（每 2 小时更新一次）。本页不会自动刷新，参与任何活动前请点进活动页以官方条款为准；标「待核实」的条目来自非官方来源，请自行确认后再参与。</div>
  <div class="stats">
    <div class="stat"><b>{STATS['active']}</b><span>进行中优惠</span></div>
    <div class="stat"><b>${STATS['total']:,}</b><span>已知总价值</span></div>
    <div class="stat"><b>{STATS['pending']}</b><span>待核实条目</span></div>
    <div class="stat"><b>{STATS['endingSoon']}</b><span>即将截止</span></div>
  </div>
  <div class="tabs">{tab_html}</div>
  <section id="list">
{cards}
  </section>
  <div class="empty" id="empty">这个分类下暂时没有条目。</div>
  <footer><a class="back" href="index.html">← 返回小工具首页</a><br>© 2026 · 快照生成于 {SNAPSHOT_TIME}，数据来源见每条的「信息来源」。</footer>
</main>
<script>
  const tabs=document.querySelectorAll('.tab'), cards=[...document.querySelectorAll('.card')], empty=document.getElementById('empty');
  tabs.forEach(t=>t.addEventListener('click',()=>{{
    tabs.forEach(x=>x.classList.remove('on')); t.classList.add('on');
    const f=t.dataset.f; let n=0;
    cards.forEach(c=>{{
      let show = f==='all' || (f==='soon' ? (c.dataset.end!=='9999' && c.dataset.end<='2026-12-04') : f==='top' ? (+c.dataset.val>=200) : c.dataset.cat===f);
      c.style.display=show?'':'none'; if(show)n++;
    }});
    empty.style.display=n?'none':'block';
  }}));
</script>
</body>
</html>'''

out = "/home/hatch/workspace/ccgh101-github-io/global-deal-hunter.html"
with open(out, "w", encoding="utf-8") as f:
    f.write(PAGE)
print("written", out, len(PAGE.encode("utf-8")), "bytes, cards:", PAGE.count('<article'))
assert "ccgh101" not in PAGE.lower(), "identity leak!"
print("identity check OK (no ccgh101)")
