"""Rebuild Fig. 1 with the original CTF Foundry linework and four-role review."""
from html import escape
from pathlib import Path

INK = '#1a1c1f'
NOTE = '#35373a'
GLYPH = '#565759'
GREY = '#88898b'
RULE = '#969798'
RETURN = '#d97b38'
FEEDBACK = '#a15f30'

# Reused paths from the original CTF Foundry overview. The drawing is self-contained.
MATERIAL_TO_ACCEPTANCE = """<g id="cf-sources">
<g transform="translate(23 89) scale(0.95)">
<g>
<path d="M-18-14v27c0 9 36 9 36 0v-27Z" fill="#d3d4d4" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
<path d="M-18-5c0 9 36 9 36 0m-36 9c0 9 36 9 36 0" fill="none" stroke="#ffffff" stroke-width="2.7" stroke-linejoin="round" stroke-linecap="round"/>
<ellipse cx="0" cy="-14" rx="18" ry="6.4" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
<path d="M-11-5l4 1M-11 4l4 1M-11 13l4 1" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
</g>
</g>
<text x="52" y="94.8575" font-size="16.5" font-weight="400" text-anchor="start" fill="#1a1c1f">软件/数据</text>
<g transform="translate(23 190) scale(0.95)">
<g>
<path d="M-18-14v27c0 9 36 9 36 0v-27Z" fill="#d3d4d4" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
<path d="M-18-5c0 9 36 9 36 0m-36 9c0 9 36 9 36 0" fill="none" stroke="#ffffff" stroke-width="2.7" stroke-linejoin="round" stroke-linecap="round"/>
<ellipse cx="0" cy="-14" rx="18" ry="6.4" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
<path d="M-11-5l4 1M-11 4l4 1M-11 13l4 1" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
</g>
</g>
<text x="52" y="195.8575" font-size="16.5" font-weight="400" text-anchor="start" fill="#1a1c1f">背景资料</text>
<g transform="translate(23 270) scale(0.95)">
<g>
<path d="M-18-14v27c0 9 36 9 36 0v-27Z" fill="#d3d4d4" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
<path d="M-18-5c0 9 36 9 36 0m-36 9c0 9 36 9 36 0" fill="none" stroke="#ffffff" stroke-width="2.7" stroke-linejoin="round" stroke-linecap="round"/>
<ellipse cx="0" cy="-14" rx="18" ry="6.4" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
<path d="M-11-5l4 1M-11 4l4 1M-11 13l4 1" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
</g>
</g>
<text x="52" y="275.8575" font-size="16.5" font-weight="400" text-anchor="start" fill="#1a1c1f">示例题面</text>
</g>
<g id="cf-input-links">
<path d="M134 190H143Q151 190 151 198V262Q151 270 143 270H134" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M151 230L192 230" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(192 230) rotate(0) scale(1)"/>
<path d="M143 89L193 89" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(193 89) rotate(0) scale(1)"/>
<text x="167" y="76.5025" font-size="15.5" font-weight="400" text-anchor="middle" fill="#35373a">副本</text>
</g>
<g id="cf-model-and-sandbox">
<g transform="translate(226 89) scale(1.04)">
<g>
<rect x="-23" y="-17" width="46" height="34" rx="4" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-22-8H22M-17-12h1m4 0h1m4 0h1M-13-1l6 5-6 5M-1 9h12" stroke-width="2.1" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round"/>
</g>
</g>
<text x="226" y="131.8575" font-size="16.5" font-weight="500" text-anchor="middle" fill="#1a1c1f">隔离环境</text>
<path d="M212 192L212 144" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(212 144) rotate(-90) scale(1)"/>
<path d="M240 144L240 192" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(240 192) rotate(90) scale(1)"/>
<text x="184" y="172.5025" font-size="15.5" font-weight="400" text-anchor="middle" fill="#35373a">操作</text>
<text x="268" y="172.5025" font-size="15.5" font-weight="400" text-anchor="middle" fill="#35373a">结果</text>
<g transform="translate(226 230) scale(1.04)">
<g>
<path d="M0-28l24 14v28L0 28l-24-14v-28Z" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M0 0l24-14v28L0 28Z" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-24-14L0 0v28" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
</g>
</g>
<text x="226" y="290.2125" font-size="17.5" font-weight="700" text-anchor="middle" fill="#1a1c1f">出题模型</text>
<path d="M260 230L288 230" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(288 230) rotate(0) scale(1)"/>
</g>
<g id="cf-generated-files">
<path d="M303 115h-2q-9 0-9 9v212q0 9 9 9h2M427 115h2q9 0 9 9v212q0 9-9 9h-2" fill="none" stroke="#969798" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.3"/>
<rect x="306" y="112" width="118" height="36" rx="6" fill="#efefef" stroke-width="1.15"/>
<text x="365" y="135.8575" font-size="16.5" font-weight="400" text-anchor="middle" fill="#1a1c1f">题面</text>
<rect x="306" y="162" width="118" height="36" rx="6" fill="#efefef" stroke-width="1.15"/>
<text x="365" y="185.8575" font-size="16.5" font-weight="400" text-anchor="middle" fill="#1a1c1f">生成程序</text>
<rect x="306" y="212" width="118" height="36" rx="6" fill="#efefef" stroke-width="1.15"/>
<text x="365" y="235.8575" font-size="16.5" font-weight="400" text-anchor="middle" fill="#1a1c1f">参考解</text>
<rect x="306" y="262" width="118" height="36" rx="6" fill="#efefef" stroke-width="1.15"/>
<text x="365" y="285.8575" font-size="16.5" font-weight="400" text-anchor="middle" fill="#1a1c1f">评分程序</text>
<rect x="306" y="312" width="118" height="36" rx="6" fill="#efefef" stroke-width="1.15"/>
<text x="365" y="335.8575" font-size="16.5" font-weight="400" text-anchor="middle" fill="#1a1c1f">正例与负例</text>
</g>
<g id="cf-original-assets">
<path d="M23 61V38Q23 28 33 28H491Q501 28 501 38V122" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(501 126) rotate(90) scale(1)"/>
<text x="263" y="18.502499999999998" font-size="15.5" font-weight="400" text-anchor="middle" fill="#35373a">原始文件</text>
<path d="M442 230L467 230" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(467 230) rotate(0) scale(1)"/>
</g>
<g id="cf-assembly">
<rect x="516" y="65" width="122" height="37" rx="6" fill="#ffffff" stroke="#224464" stroke-width="1.15" stroke-linejoin="miter" stroke-linecap="butt"/>
<text x="577" y="89.3575" font-size="16.5" font-weight="400" text-anchor="middle" fill="#35373a">专属校验码</text>
<path d="M545 108V133Q545 142 536 142H520" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(516 142) rotate(180) scale(1)"/>
<circle cx="501" cy="142" r="11" fill="#ffffff" stroke="#88898b" stroke-width="1.35" stroke-linejoin="miter" stroke-linecap="butt"/>
<path d="M495 142h12m-6-6v12" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.5"/>
<path d="M501 158L501 195" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(501 195) rotate(90) scale(1)"/>
<g transform="translate(501 230) scale(1)">
<g>
<path d="M-4-25h8l1.4 6.5 4 1.8 6-3.8 5.4 5.6-3.8 5.5 1.8 4.3L25-4v8l-6.3 1.2L17 9.5l3.6 5.5-5.5 5.6-5.7-3.7-4.1 1.7L4 25h-8l-1.4-6.4-4.2-1.7-5.4 3.7-5.7-5.6 3.8-5.6-1.9-4.3L-25 4v-8l6.3-1.3 1.8-4.1-3.7-5.6 5.6-5.5 5.5 3.7 4.1-1.8Z" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<circle r="11.5" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<circle r="6" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
</g>
</g>
<text x="501" y="290.2125" font-size="17.5" font-weight="500" text-anchor="middle" fill="#1a1c1f">组装题包</text>
<path d="M535 230L557 230" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(557 230) rotate(0) scale(1)"/>
</g>
<g id="cf-acceptance">
<rect x="561" y="116" width="147" height="228" rx="12" fill="#ffffff" stroke="#969798" stroke-width="1.15" stroke-dasharray="5, 5" stroke-linejoin="miter" stroke-linecap="butt"/>
<text x="634.5" y="146.2125" font-size="17.5" font-weight="700" text-anchor="middle" fill="#1a1c1f">自动验收</text>
<rect x="572" y="156.5" width="125" height="29" rx="5" fill="#efefef" stroke-width="1.15"/>
<text x="634.5" y="176.7155" font-size="16.1" font-weight="400" text-anchor="middle" fill="#1a1c1f">原件核验</text>
<rect x="572" y="193.5" width="125" height="29" rx="5" fill="#efefef" stroke-width="1.15"/>
<text x="634.5" y="213.7155" font-size="16.1" font-weight="400" text-anchor="middle" fill="#1a1c1f">泄漏检查</text>
<rect x="572" y="230.5" width="125" height="29" rx="5" fill="#efefef" stroke-width="1.15"/>
<text x="634.5" y="250.7155" font-size="16.1" font-weight="400" text-anchor="middle" fill="#1a1c1f">构建一致性</text>
<rect x="572" y="267.5" width="125" height="29" rx="5" fill="#efefef" stroke-width="1.15"/>
<text x="634.5" y="287.7155" font-size="16.1" font-weight="400" text-anchor="middle" fill="#1a1c1f">判分测试</text>
<rect x="572" y="304.5" width="125" height="29" rx="5" fill="#efefef" stroke-width="1.15"/>
<text x="634.5" y="324.7155" font-size="16.1" font-weight="400" text-anchor="middle" fill="#1a1c1f">参考解验证</text>
</g>"""
SOLVER = """<g transform="translate(969 92) scale(1.03)">
<g>
<circle cy="-14" r="8" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-16 7Q-16-5 0-5T16 7" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-19 4h38l-3 15h-32Z" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-22 20h44" stroke-width="2.6" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round"/>
<circle cy="12" r="1.9" fill="#565759"/>
</g>
</g>"""
FROZEN = """<g transform="translate(765 230) scale(1)">
<g>
<path d="M0-27l24 13v28L0 27l-24-13v-28Z" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M0-1l24-13v28L0 27Z" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-24-14L0-1v28" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-16-18L8-5.5v9l7-4v-9l-24-12Z" stroke-width="1.25" fill="#d3d4d4" stroke="#565759" stroke-linejoin="round" stroke-linecap="round"/>
<path d="M-17 6l9 5m-9 0 6 3" fill="none" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
</g>
</g>
<text x="765" y="290.2125" font-size="17.5" font-weight="700" text-anchor="middle" fill="#1a1c1f">冻结题包</text>"""
ASSESSMENT = """<g id="cf-independent-evaluation">
<path d="M798 230H813V102Q813 92 823 92H938" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(940 92) rotate(0) scale(1)"/>
<text x="874" y="76.6445" font-size="15.9" font-weight="400" text-anchor="middle" fill="#35373a">题面与环境</text>
<path d="M813 230V270Q813 279 822 279H897" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(899 279) rotate(0) scale(1)"/>
<text x="858" y="260.4315" font-size="15.3" font-weight="400" text-anchor="middle" fill="#35373a">评分程序</text>
<circle cx="813" cy="230" r="3.25" fill="#88898b"/>
<g transform="translate(969 92) scale(1.03)">
<g>
<circle cy="-14" r="8" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-16 7Q-16-5 0-5T16 7" fill="#efefef" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-19 4h38l-3 15h-32Z" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"/>
<path d="M-22 20h44" stroke-width="2.6" fill="#ffffff" stroke="#565759" stroke-linejoin="round" stroke-linecap="round"/>
<circle cy="12" r="1.9" fill="#565759"/>
</g>
</g>
<text x="969" y="143.2125" font-size="17.5" font-weight="700" text-anchor="middle" fill="#1a1c1f">正式盲解</text>
<path d="M969 153L969 201" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(969 201) rotate(90) scale(1)"/>
<text x="957" y="181.5025" font-size="15.5" font-weight="400" text-anchor="end" fill="#35373a">提交答案</text>
</g>
<g id="cf-grading">
<rect x="904" y="207" width="130" height="125" rx="10" fill="#efefef" stroke-width="1.15"/>
<text x="969" y="235.2125" font-size="17.5" font-weight="700" text-anchor="middle" fill="#1a1c1f">自动评分</text>
<rect x="914" y="248" width="110" height="32" rx="6" fill="#ffffff" stroke="#224464" stroke-width="1.15" stroke-linejoin="miter" stroke-linecap="butt"/>
<text x="969" y="269.751" font-size="16.2" font-weight="400" text-anchor="middle" fill="#35373a">校验码</text>
<rect x="914" y="289" width="110" height="32" rx="6" fill="#ffffff" stroke="#224464" stroke-width="1.15" stroke-linejoin="miter" stroke-linecap="butt"/>
<text x="969" y="310.751" font-size="16.2" font-weight="400" text-anchor="middle" fill="#35373a">任务结果</text>
<path d="M969 337L969 357" fill="none" stroke="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.45"/>
<path d="M0 0L-8-4.5V4.5Z" fill="#88898b" stroke-linejoin="round" stroke-linecap="round" stroke-width="0" transform="translate(969 357) rotate(90) scale(1)"/>
<text x="969" y="379.8575" font-size="16.5" font-weight="500" text-anchor="middle" fill="#1a1c1f">得分与作答记录</text>
</g>"""

def draw():
    lines = []
    emit = lines.append
    def group(name, translate=None):
        move = f' transform="translate({translate})"' if translate else ''
        emit(f'<g id="cf-{name}"{move}>')
    def end():
        emit('</g>')
    def txt(x, y, msg, size=15.5, weight=400, fill=NOTE, anchor='middle'):
        emit(f'<text x="{x}" y="{y+size*.355:.3f}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}" fill="{fill}">{escape(msg)}</text>')
    def path(d, stroke=GREY, width=1.45, dash=''):
        attr=f' stroke-dasharray="{dash}"' if dash else ''
        emit(f'<path d="{d}" fill="none" stroke="{stroke}" stroke-linejoin="round" stroke-linecap="round" stroke-width="{width}"{attr}/>')
    def head(x,y,a=0,c=GREY,s=1):
        emit(f'<path d="M0 0L-8-4.5V4.5Z" fill="{c}" stroke-width="0" transform="translate({x} {y}) rotate({a}) scale({s})"/>')
    def arrow(d, x, y, a=0):
        path(d)
        head(x,y,a)
    def dot(x,y,r=3.25,c=GREY):
        emit(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{c}"/>')
    emit('<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-labelledby="method-title method-description" viewBox="0 0 1440 632" height="632" width="1440" font-family="Noto Sans CJK SC, PingFang SC, Microsoft YaHei, sans-serif" xml:lang="zh-CN">')
    emit('<title id="method-title">CTF Foundry 四角色框架总览</title>')
    emit('<desc id="method-description">出题模型利用隔离环境、背景资料和示例题面生成题包文件。系统加入原始文件和校验码，自动验收后，试解者用公开题面和环境作答。评审者结合试解记录和脱敏材料作出决策。修复不占演化轮次，最多演化三轮。系统择优冻结版本，正式盲解与训练轨迹采样相互独立。</desc>')
    emit('<rect width="1440" height="632" fill="#fff"/>')
    emit('<g transform="translate(13 31) scale(1.11)">')
    emit(MATERIAL_TO_ACCEPTANCE)

    # The submitted package has two views. Only the reviewer can see private logic.
    group('trial-and-review')
    path('M713 230H737')
    dot(737,230)
    arrow('M737 230V102Q737 92 747 92H823',825,92)
    txt(780,72,'题面与环境')
    arrow('M737 230H819',821,230)
    txt(780,212,'脱敏源码')
    emit(SOLVER.replace('translate(969 92)','translate(854 92)'))
    txt(854,137,'独立试解',17.5,700,INK)
    arrow('M840 153V193',840,197,90)
    txt(825,174,'试解记录',15.5,400,NOTE,'end')
    arrow('M868 196V157',868,153,-90)
    txt(882,174,'按需复核',15.5,400,NOTE,'start')
    group('reviewer','854 230')
    emit('<rect x="-20" y="-20" width="34" height="43" rx="3.5" fill="#efefef" stroke="#565759" stroke-width="1.75"/>')
    emit('<rect x="-12" y="-24" width="18" height="8" rx="2" fill="white" stroke="#565759" stroke-width="1.75"/>')
    path('M-13 -8H6M-13 0H-3M-13 8H-8M-13 16H-6',GLYPH,1.75)
    emit('<circle cx="9" cy="8" r="11.4" fill="#fff" stroke="#565759" stroke-width="1.95"/>')
    path('M4 8l3.5 3.5 6.5-7',GLYPH,1.9)
    path('M17.5 16.5l8.2 8.2',GLYPH,3.35)
    end()
    txt(854,284,'独立评审',17.5,700,INK)
    arrow('M889 230H960',963,230)
    txt(926,212,'择优')
    end()

    # Separate the official attempt from the optional downstream data workflow.
    group('selected-version','230 0')
    emit(FROZEN)
    emit(ASSESSMENT)
    group('resampling')
    path('M813 230V414Q813 424 823 424H900')
    head(903,424)
    txt(858,405,'抽样求解')
    emit('<g transform="translate(926 424)" stroke="#565759" stroke-width="1.65" stroke-linejoin="round" stroke-linecap="round" fill="white">')
    emit('<path d="M-17 -15H8V13H-17Z" fill="#efefef"/><path d="M-11 -9H14V19H-11Z"/><path d="M-5 -2H8M-5 5H8M-5 12H3" fill="none"/></g>')
    txt(951,424,'训练轨迹',16.5,500,INK,'start')
    end()
    end()

    group('repair-and-evolution')
    path('M634 349V364q0 10 -10 10H468M382 374H236q-10 0-10-10V307',RETURN,1.6)
    head(226,303,-90,RETURN)
    path('M501 303V364Q501 374 491 374',RETURN,1.6)
    txt(425,374,'退回修复',16.2,500,FEEDBACK)
    path('M854 303V414Q854 424 844 424H642M438 424H236Q226 424 226 414V364',RETURN,1.6)
    txt(540,424,'修复缺陷 / 最多演化 3 轮',16.2,500,FEEDBACK)
    end()

    group('stage-labels')
    edges = (3,158,453,720,949,1270)
    titles = ('素材抽样','模型出题','题包构建与验收','试解与评审','冻结、评测与采样')
    for x in edges:
        path(f'M{x} 457v36', RULE,1,'5 4')
    for left,right,title in zip(edges,edges[1:],titles):
        x=(left+right)/2
        pad=len(title)*8.75+9
        txt(x,475,title,17.5,700,INK)
        path(f'M{left+8} 475H{x-pad}M{x+pad} 475H{right-8}',RULE,1.1,'5 5')
        head(left+6,475,180,RULE,.8)
        head(right-6,475,0,RULE,.8)
    end()
    end()
    emit('</svg>')
    return '\n'.join(lines)+'\n'

if __name__ == '__main__':
    out = Path(__file__).resolve().parents[1] / 'figures'
    out.mkdir(exist_ok=True)
    (out/'01-overview.svg').write_text(draw(), encoding='utf-8')

