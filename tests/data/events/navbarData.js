// 導覽列選單資料
// id       : 唯一識別
// label    : 顯示文字
// href     : 父層連結（有子選單時留空）
// target   : "_blank" 開新分頁，預設 "_self"（有子選單時無效）
// children : 子選單陣列（空陣列 = 無子選單）
//   └ label  : 子項顯示文字
//   └ href   : 子項連結
//   └ target : "_blank" 開新分頁，預設 "_self"

// ── 環境判斷與網址工具（與 navbar.js 保持一致）──────────────────
const isAlpha = window.location.hostname.includes("alpha-maplestoryclassic");
const DOMAIN = {
    web: isAlpha
        ? "https://alpha-maplestoryclassic.beanfun.com"
        : "https://maplestoryclassic.beanfun.com",
};

/**
 * 組合完整網址
 * @param {string} path - 路徑（可省略，省略時回傳根網域）
 * @returns {string}
 */
function webUrl(path = "") {
    if (!path) return DOMAIN.web;
    return `${DOMAIN.web}${path.startsWith("/") ? path : `/${path}`}`;
}

export const navbarData = [
    {
        id: "news",
        label: "最新消息",
        href: webUrl("/Main?kind=all"),
        children: [
            { label: "所有公告", href: webUrl("/Main?kind=all") },
            { label: "活動公告", href: webUrl("/Main?kind=760") },
            { label: "更新公告", href: webUrl("/Main?kind=759") },
            { label: "重要公告", href: webUrl("/Main?kind=758") },
        ],
    },
    {
        id: "book",
        label: "楓葉圖書",
        href: "",
        children: [
            { label: "玩法說明",     href: "https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=17819" },
            { label: "職業介紹",     href: "https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=17814" },
            { label: "系統說明",     href: "https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=17818" },
            { label: "機率商品說明", href: "https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=17816" },
        ],
    },
     {
        id: "download",
        label: "下載專區",
        href: webUrl("/Download"),
        children: [],
    },
    {
        id: "member",
        label: "楓葉會員",
        href: "",
        children: [
            { label: "客服中心",        href: "https://mstc.crm.gamania.com/hc/zh-tw/requests/new" },
            { label: "使用規章",        href: "https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=17820" },
            { label: "Code of Conduct", href: "https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=17821" },
            { label: "帳號綁定",        href: "https://maplestoryclassic-event.beanfun.com/AccountBind/Index", target: "_blank" }
        ],
    },
    {
        id: "goto",
        label: "前往新楓之谷",
        href: "https://maplestory.beanfun.com/Main",
        target: "_blank",
        children: [],
    },
    {
        id: "hk",
        label: "香港專區",
        href: "https://bfweb.hk.beanfun.com/",
        children: [],
    },
];

export const gameOpenTime = "2026-07-23T14:00:00+08:00";

// 手機版 App 下載連結
export const mobileStoreLinks = {
    apple:  "#",
    google: "#",
};