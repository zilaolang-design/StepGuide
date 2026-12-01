# -*- coding: utf-8 -*-
"""界面主题：浅色 + 品牌绿（对应 StepShot 的绿色调）。"""
import os

ACCENT = "#2eae6a"
ACCENT_DARK = "#1d8a52"
INK = "#20242a"
MUTED = "#6b7280"
LINE = "#e2e8e4"

# 复选框的勾选样式走 QSS 贴图，只有文件路径能写进 QSS（不能像 icons.icon
# 那样运行时染色）。用绝对路径 + 正斜杠，打包后也能找到。
CHECK_SVG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "icons", "check_white.svg").replace("\\", "/")

QSS = f"""
* {{ font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif; }}
QMainWindow, QDialog {{ background: #f7f9f8; }}
QWidget {{ color: {INK}; font-size: 13px; }}

/* 复选框：别跟着系统强调色走（有些机器强调色是红的，勾选像报警） */
QCheckBox::indicator {{
    width: 15px; height: 15px; border-radius: 4px;
    border: 1px solid #c3ccc6; background: #ffffff;
}}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT};
    image: url("{CHECK_SVG}");
}}
QCheckBox::indicator:checked:hover {{ background: {ACCENT_DARK}; border-color: {ACCENT_DARK}; }}
QCheckBox::indicator:disabled {{ background: #f2f5f3; border-color: #dde3df; }}

/* 顶部品牌栏 */
#BrandBar {{ background: {ACCENT}; }}
#BrandLogo {{ color: #ffffff; font-size: 22px; font-weight: 700; letter-spacing: .5px; }}
#BrandSub {{ color: rgba(255,255,255,.82); font-size: 11px; }}

/* 选项卡 */
QTabWidget::pane {{ border: none; background: transparent; }}
QTabBar::tab {{
    background: {ACCENT_DARK}; color: rgba(255,255,255,.9);
    padding: 12px 26px; font-size: 14px; border: none; margin-right: 2px;
}}
QTabBar::tab:selected {{ background: #f7f9f8; color: {ACCENT_DARK}; font-weight: 700; }}
QTabBar::tab:hover {{ background: {ACCENT}; }}

/* 卡片 */
#Card {{ background: #ffffff; border: 1px solid {LINE}; border-radius: 14px; }}
#HeroTitle {{ font-size: 30px; font-weight: 700; color: {ACCENT}; }}
#HeroRule {{ background: {ACCENT}; min-height: 2px; max-height: 2px; }}
#Hint {{ color: {MUTED}; font-size: 12px; }}
#SectionTitle {{ font-size: 15px; font-weight: 700; }}

/* 主按钮 */
QPushButton {{
    background: #ffffff; border: 1px solid #cfd8d2; border-radius: 8px;
    padding: 8px 16px; color: {INK};
}}
QPushButton:hover {{ border-color: {ACCENT}; color: {ACCENT_DARK}; }}
QPushButton:pressed {{ background: #eef6f1; }}
QPushButton:disabled {{ color: #aeb6b0; border-color: #e6ebe8; }}

QPushButton#Primary {{
    background: {ACCENT}; border: none; color: #ffffff; font-size: 15px;
    font-weight: 700; padding: 14px 30px; border-radius: 9px;
}}
QPushButton#Primary:hover {{ background: {ACCENT_DARK}; }}
QPushButton#Primary:disabled {{ background: #b9d9c7; }}

QPushButton#Ghost {{ background: transparent; border: 1px solid {ACCENT}; color: {ACCENT_DARK}; }}

/* 输入控件 */
QLineEdit, QComboBox, QTextEdit, QPlainTextEdit {{
    background: #ffffff; border: 1px solid #d5ddd8; border-radius: 7px;
    padding: 7px 10px; selection-background-color: #bfe6d2;
}}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {{
    border-color: {ACCENT};
}}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{
    background: #ffffff; border: 1px solid {LINE}; selection-background-color: #e8f5ee;
    selection-color: {INK}; outline: none;
}}

QRadioButton {{ spacing: 8px; padding: 4px 0; }}

/* 列表 / 表格 */
QListWidget, QTableWidget {{
    background: #ffffff; border: 1px solid {LINE}; border-radius: 10px;
    outline: none; gridline-color: #eef2ef;
}}
QListWidget::item {{ padding: 6px; border-bottom: 1px solid #f1f5f2; }}
QListWidget::item:selected {{ background: #e8f5ee; color: {INK}; }}
QHeaderView::section {{
    background: #f2f6f4; border: none; border-bottom: 1px solid {LINE};
    padding: 8px; font-weight: 700; color: #4b5563;
}}
QTableWidget::item:selected {{ background: #e8f5ee; color: {INK}; }}

QStatusBar {{ background: #ffffff; border-top: 1px solid {LINE}; color: {MUTED}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #cfdad4; border-radius: 5px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}

/* 编辑命令栏（图标工具条） */
#EditBar {{ background: #ffffff; border: 1px solid {LINE}; border-radius: 10px; }}
#EditBarCap {{ color: {ACCENT}; font-size: 12px; font-weight: 700; letter-spacing: .5px; }}
#EditBar QToolButton {{
    background: transparent; border: 1px solid transparent; border-radius: 7px;
    padding: 5px;
}}
#EditBar QToolButton:hover {{ background: #eef6f1; border-color: #cfe6da; }}
#EditBar QToolButton:checked {{ background: #d9efe2; border-color: {ACCENT}; }}
#EditBar QToolButton:disabled {{ background: transparent; }}
#EditBar QSpinBox {{ padding: 3px 6px; }}

/* ===== 顶部导航（StepShot 风格） ===== */
#NavBtn {{
    background: transparent; border: none; color: rgba(255,255,255,.88);
    font-size: 14px; padding: 10px 22px; border-radius: 0;
}}
#NavBtn:hover {{ background: rgba(255,255,255,.12); }}
#NavBtn:checked {{ background: #ffffff; color: {ACCENT_DARK}; font-weight: 700; }}

/* ===== 编辑器功能区（Ribbon） ===== */
QTabWidget#Ribbon::pane {{
    border: 1px solid {LINE}; border-radius: 10px; background: #ffffff; top: -1px;
}}
QTabWidget#Ribbon > QTabBar::tab {{
    background: transparent; color: #4b5563; font-size: 13px;
    padding: 4px 16px; margin-right: 2px; border-radius: 8px 8px 0 0;
}}
QTabWidget#Ribbon > QTabBar::tab:selected {{
    background: #ffffff; color: {ACCENT_DARK}; font-weight: 700;
    border: 1px solid {LINE}; border-bottom: none;
}}
#RibbonBtn {{
    background: transparent; border: none; border-radius: 8px;
    padding: 2px 5px; color: {INK}; font-size: 11px;
}}
/* 功能区里的下拉/数字框：定高 21，靠缩字号和内边距让文字完整显示 */
QTabWidget#Ribbon QComboBox, QTabWidget#Ribbon QSpinBox {{
    font-size: 11px; padding: 0px 2px; border-radius: 5px;
    border: 1px solid #cfd8d2; background: #ffffff;
}}
QTabWidget#Ribbon QComboBox::drop-down {{
    width: 14px; border: none; background: transparent;
}}
QTabWidget#Ribbon QComboBox QAbstractItemView {{
    font-size: 12px; padding: 2px;
}}
/* 功能区横向滚动条：细条，别把功能区顶高 */
QTabWidget#Ribbon QScrollBar:horizontal {{
    height: 8px; background: transparent; margin: 0 2px;
}}
QTabWidget#Ribbon QScrollBar::handle:horizontal {{
    background: #cfd8d2; border-radius: 4px; min-width: 40px;
}}
QTabWidget#Ribbon QScrollBar::handle:horizontal:hover {{ background: #b6c4bb; }}
QTabWidget#Ribbon QScrollBar::add-line, QTabWidget#Ribbon QScrollBar::sub-line {{
    width: 0; height: 0;
}}
QTabWidget#Ribbon QScrollBar::add-page, QTabWidget#Ribbon QScrollBar::sub-page {{
    background: transparent;
}}
#RibbonBtn:hover {{ background: #eef6f1; }}
#RibbonBtn:pressed {{ background: #d9efe2; }}
/* 选中的工具：实心主题色 + 白图标（否则一片灰按钮，看不出当前在用什么） */
#RibbonBtn:checked {{
    background: {ACCENT}; color: #ffffff; border: 1px solid {ACCENT_DARK};
    font-weight: 700;
}}
#RibbonBtn:checked:hover {{ background: {ACCENT_DARK}; }}
#RibbonBtn:disabled {{ color: #b7c0ba; }}

/* ===== 左侧大按钮（继续录制 / 补拍截图） ===== */
#SideBtn {{
    border-radius: 9px; font-size: 13px; font-weight: 700;
    padding: 12px 14px; text-align: center;
}}
#SideBtn#Continue {{ background: {ACCENT}; color: #fff; border: none; }}
#SideBtn#Continue:hover {{ background: {ACCENT_DARK}; }}
#SideBtn#AddShot {{ background: #ffffff; color: {ACCENT_DARK}; border: 1px solid {ACCENT}; }}
#SideBtn#AddShot:hover {{ background: #eef6f1; }}

/* 资料库列表：条目全是自定义 widget（表头 / 教程行），item padding 会让
   setItemWidget 的控件矩形被四周缩进 6px（表头 30px 只剩 17px，文字被裁） */
#GuideList {{ background: #ffffff; border: 1px solid {LINE}; border-radius: 10px; }}
#GuideList::item {{ border-bottom: 1px solid #f1f5f2; padding: 0px; }}
#GuideList::item:selected {{ background: #d8f0e3; border-left: 3px solid {ACCENT};
                            border-radius: 6px; color: {ACCENT_DARK}; }}
#GuideList::item:selected:active {{ background: #cbebdb; }}
#GuideList::item:hover:!selected {{ background: #f4faf6; }}
#GroupItem {{ background: #f2f6f4; color: {MUTED}; font-size: 12px;
              padding: 4px 10px; border: none; }}
#GuideRow {{ background: transparent; }}
#GuideName {{ color: {ACCENT_DARK}; font-size: 14px; font-weight: 600; }}
#GuideDate {{ color: {MUTED}; font-size: 11px; }}
#GuideRowBtn {{ background: transparent; border: 1px solid #cfd8d2;
                border-radius: 6px; color: {MUTED}; padding: 2px 10px; }}
#GuideRowBtn:hover {{ color: #d9534f; border-color: #d9534f; }}

/* ===== 设置侧栏 ===== */
#SettingsNav {{
    background: {ACCENT_DARK}; border-radius: 10px;
}}
#SettingsNav::item {{
    color: rgba(255,255,255,.85); padding: 12px 16px;
    border-bottom: 1px solid rgba(255,255,255,.12);
}}
#SettingsNav::item:selected {{ background: rgba(255,255,255,.16); color: #fff; }}
#SettingsTitle {{ font-size: 26px; font-weight: 700; color: {ACCENT}; }}
/* 设置页滚动区：透明底，别让视口把页面底色染成灰 */
#SettingsScroll, #SettingsScroll > QWidget > QWidget {{ background: transparent; }}
#SettingsScroll {{ border: none; }}
#MarkerPreview {{
    background: #f6f8f7; border: 1px solid #e2e8e4; border-radius: 10px;
    padding: 4px;
}}
#MarkerPreview QLabel {{ background: transparent; }}

/* ===== 编辑器图层面板 ===== */
#LayerBar {{
    background: #ffffff; border: 1px solid #e2e8e4; border-radius: 10px;
}}
#LayerBtn {{
    background: transparent; border: 1px solid transparent; border-radius: 8px;
    padding: 4px 10px; color: #3c4a42; font-size: 12.5px;
}}
#LayerBtn:hover {{ background: #f1f5f2; }}
QToolButton#LayerBtn:checked {{
    background: {ACCENT}; border-color: {ACCENT}; color: #ffffff;
}}
QToolButton#LayerBtn:checked:hover {{ background: {ACCENT_DARK}; }}
#LayerAct {{
    background: #f6f8f7; border: 1px solid #dfe7e2; border-radius: 8px;
    padding: 4px 12px; font-size: 12.5px; color: #37453d;
}}
#LayerAct:hover {{ background: #eaf3ee; border-color: {ACCENT}; color: {ACCENT_DARK}; }}

/* 录屏播放舞台（没画面时保持深色，避免闪白） */
#ClipStage {{ background: #0b0f0d; border-radius: 10px; }}

/* 录制悬浮条 */
#Overlay {{ background: rgba(24,28,26,235); border-radius: 12px; }}
#Overlay QLabel {{ color: #ffffff; }}
#RecDot {{ color: #ff5c5c; font-size: 16px; }}
#Overlay QPushButton {{
    background: rgba(255,255,255,.12); border: 1px solid rgba(255,255,255,.25);
    color: #ffffff; padding: 4px 12px; border-radius: 7px;
}}
#Overlay QPushButton:hover {{ background: rgba(255,255,255,.22); }}
"""
