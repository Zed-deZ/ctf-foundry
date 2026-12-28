"""Redraw the CTF Foundry plates from the saved statistics and Fig. 1 symbols."""
import json
import sys
import xml.etree.ElementTree as ET
from html import escape
from pathlib import Path

import overview
from overview import INK, NOTE, GLYPH, GREY, RULE, RETURN, FEEDBACK

OUT = Path(__file__).resolve().parents[1]
FIG = OUT / 'figures'
FIG.mkdir(exist_ok=True)
STATS = json.loads((OUT/'data/summary.json').read_text(encoding='utf-8'))
WHITE, FILL, BLUE = '#ffffff', '#efefef', '#224464'
SANS = 'Noto Sans CJK SC, PingFang SC, Microsoft YaHei, sans-serif'
MONO = 'DejaVu Sans Mono, Consolas, monospace'

# Fig. 1 is the source of the common actors, files, sandbox and data stores.
def symbols():
    diagram = ET.fromstring(overview.draw())
    for node in diagram.iter():
        node.tag = node.tag.split('}')[-1]

    def glyph(group, pos):
        node = diagram.find(f".//g[@id='cf-{group}']").findall('g')[pos]
        node.attrib.pop('transform', None)
        return ET.tostring(node, encoding='unicode').strip()

    return {
        'package': glyph('selected-version', 0),
        'reviewer': glyph('trial-and-review', 1),
        'solver': glyph('trial-and-review', 0),
        'author': glyph('model-and-sandbox', 1),
        'terminal': glyph('model-and-sandbox', 0),
        'data': glyph('sources', 0),
        'pages': glyph('resampling', 0),
        'gear': glyph('assembly', 0),
        'file': '''<g stroke="#565759" stroke-width="1.75">
<path d="M-10-13H2l8 8v18h-20Z" fill="white"/>
<path d="M2-13v8h8" fill="#efefef"/>
<path d="M-5-1H5M-5 4h10M-5 9h5" stroke-width="1.4" fill="none"/></g>''',
        'folder': '''<g stroke="#565759" stroke-width="1.75">
<path d="M-15-9q0-2 2-2h9l4 4h13q2 0 2 2v13q0 3-3 3h-24q-3 0-3-3Z" fill="#d3d4d4"/>
<path d="M-15-4h30v12q0 3-3 3h-24q-3 0-3-3Z" fill="white"/></g>''',
        'target': '''<g stroke="#565759" stroke-width="1.75" fill="white">
<circle cx="-2" cy="2" r="20" fill="#efefef"/><circle cx="-2" cy="2" r="13"/>
<circle cx="-2" cy="2" r="5" fill="#d3d4d4"/>
<path d="M-2 2L19 -19M12 -12V-20L21 -27V-20H27L20 -12Z"/></g>''',
        'plan': '''<g stroke="#565759" stroke-width="1.75" fill="#efefef">
<path d="M0 -7V8M-18 8V1H18V8" fill="none"/>
<rect x="-11" y="-21" width="22" height="14" rx="2"/>
<rect x="-25" y="8" width="14" height="12" rx="2" fill="white"/>
<rect x="-7" y="8" width="14" height="12" rx="2" fill="white"/>
<rect x="11" y="8" width="14" height="12" rx="2" fill="white"/></g>''',
        'pass': '''<circle r="20" fill="#efefef" stroke="#565759" stroke-width="1.75"/>
<path d="M-10 0l7 7L11 -8" fill="none" stroke="#565759" stroke-width="2.5"/>''',
    }


ICONS = symbols()


class Plate:
    """Fixed print coordinates. All labels remain editable text in the SVG."""
    def __init__(self, name, w, h, title, description):
        self.name = name
        self.items = []
        height = 2*round(720*h/w)
        self.emit(f'<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="{height}" '
                  f'viewBox="0 0 {w} {h}" role="img" aria-labelledby="title desc" '
                  f'font-family="{SANS}" stroke-linecap="round" stroke-linejoin="round" xml:lang="zh-CN">')
        self.emit(f'<title id="title">{escape(title)}</title>\n<desc id="desc">{escape(description)}</desc>')
        self.box(0, 0, w, h, WHITE, radius=0)

    def emit(self, text):
        self.items.append(text)

    def save(self):
        (FIG/(self.name+'.svg')).write_text('\n'.join(self.items+['</svg>\n']), encoding='utf-8')

    def start(self, name):
        self.emit(f'<g id="{name}">')

    def end(self):
        self.emit('</g>')

    def icon(self, key, x, y, scale=1):
        self.emit(f'<g transform="translate({x} {y}) scale({scale})">{ICONS[key]}</g>')

    def text(self, x, y, s, size=16.5, bold=False, color=INK, anchor='middle', mono=False):
        font = f' font-family="{MONO}"' if mono else ''
        base = y + size * (.342 if mono else .355)
        self.emit(f'<text x="{x}" y="{base:.2f}" fill="{color}" font-size="{size}" '
                  f'font-weight="{700 if bold else 400}" text-anchor="{anchor}"{font}>{escape(str(s))}</text>')

    def note(self, x, y, s, color=NOTE, size=15.5, anchor='middle'):
        self.text(x, y, s, size, color=color, anchor=anchor)

    def heading(self, x, y, s):
        self.text(x, y, s, 17.5, True)

    def box(self, x, y, w, h, bg=FILL, edge='none', radius=6, sw=1.15, dash=''):
        style = f' stroke-dasharray="{dash}"' if dash else ''
        self.emit(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" '
                  f'fill="{bg}" stroke="{edge}" stroke-width="{sw}"{style}/>')

    def line(self, d, color=GREY, width=1.45, dash=''):
        style = f' stroke-dasharray="{dash}"' if dash else ''
        self.emit(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"{style}/>')

    def point(self, x, y, r=3.25, c=GREY):
        self.emit(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{c}"/>')

    def head(self, x, y, a=0, c=GREY, s=1):
        self.emit(f'<path d="M0 0L-8-4.5V4.5Z" fill="{c}" transform="translate({x} {y}) rotate({a}) scale({s})"/>')

    def arrow(self, d, x, y, a=0, color=GREY):
        self.line(d, color, 1.6 if color==RETURN else 1.45)
        self.head(x, y, a, color)

    def right(self, x, y, end):
        self.arrow(f'M{x} {y}H{end-3}', end, y)

    def down(self, x, y, end, color=GREY):
        self.arrow(f'M{x} {y}V{end-3}', x, end, 90, color)

    def stack(self, x, cy, w, labels, row=32, gap=9, size=16.5):
        """Bracketed lists denote materials or groups of records."""
        h = (row+gap)*len(labels)-gap
        y = cy-h/2
        self.line(f'M{x-3} {y+3}h-2q-9 0 -9 9v{h-24}q0 9 9 9h2'
                  f'M{x+w+3} {y+3}h2q9 0 9 9v{h-24}q0 9 -9 9h-2',RULE,1.3)
        for i, label in enumerate(labels):
            top = y+i*(row+gap)
            self.box(x, top, w, row)
            self.text(x+w/2, top+row/2, label, size)

    def stages(self, edges, y, titles):
        """Use the same stage rule and arrowheads as the overview."""
        for x in edges:
            self.line(f'M{x} {y-18}v36', RULE,1,'5 4')
        for a,b,t in zip(edges,edges[1:],titles):
            x, gap = (a+b)/2, 8.75*len(t)+9
            self.heading(x,y,t)
            self.line(f'M{a+8} {y}H{x-gap}M{x+gap} {y}H{b-8}', RULE,1.1,'5 5')
            self.head(a+6,y,180,RULE,.8)
            self.head(b-6,y,0,RULE,.8)


def package():
    p = Plate('02-package', 1060, 553, '题包目录与运行边界',
              '题包含 14 个必备文件。系统加入原始环境文件，独立构建两次。求解者只看到公开题面和工作区。'
              '判分器读取答案和工作区终态，系统记录作答过程。')

    def branch(x, y, w, name, title, rows=()):
        p.box(x,y-19,w,38)
        p.icon('folder' if rows else 'file',x+23,y,.82)
        p.text(x+46,y,name,16.5,True,anchor='start',mono=True)
        p.note(x+w-12,y,title,GLYPH,15.4,'end')
        if rows:
            p.line(f'M{x+23} {y+19}V{rows[-1][0]-6}q0 6 6 6h14',RULE,1.1)
        for i,(yy,filename,description) in enumerate(rows):
            if i<len(rows)-1:
                p.line(f'M{x+23} {yy}h20',RULE,1.1)
            p.text(x+53,yy,filename,16,False,NOTE,'start',True)
            if description:
                shade = FEEDBACK if filename == 'assets/_env/' else GLYPH
                p.note(x+w-12,yy,description,shade,15.2,'end')

    p.start('package-contents')
    p.box(14,37,712,493,WHITE,RULE,15,dash='5 5')
    p.box(30,7,294,51,WHITE)
    p.icon('package',59,36,.83)
    p.text(91,36,'题包',17.5,True,anchor='start')
    p.text(142,36,'challenge_<id>/',17.5,True,anchor='start',mono=True)
    p.box(540,23,158,28,WHITE)
    p.note(619,36,'14 个必备文件')
    branch(36,88,316,'metadata.json','题目配置')
    branch(378,88,326,'instruction.md','题面')
    branch(36,146,316,'environment/','运行环境',[
        (183,'Dockerfile','环境定义'),(213,'setup.sh','初始化'),
        (243,'reset.sh','重置'),(273,'assets/_env/','原始文件')])
    branch(378,146,326,'generator/','文件生成',[
        (183,'parameters.json','固定参数'),(228,'generate.py','生成文件'),
        (273,'validate.py','校验文件')])
    branch(36,315,316,'solution/','参考解',[
        (353,'solve.sh','解题脚本'),(400,'evidence.json','解题依据')])
    branch(378,315,326,'tests/','评分与测试',[
        (353,'verify.py','评分程序'),(382,'positive/ready.json',''),
        (411,'negative/wrong-token.json',''),(440,'negative/missing.json','')])
    p.box(36,473,668,39)
    p.icon('folder',59,492.5,.82)
    p.text(82,492.5,'trajectories/',16.5,True,anchor='start',mono=True)
    p.note(248,492.5,'运行记录',FEEDBACK,15.4,'start')
    p.line('M336 493H374',RULE,1.1)
    p.text(392,492.5,'attempt_<id>/events.jsonl',16.5,False,NOTE,'start',True)
    p.end()

    p.start('public-interface')
    p.box(843,37,202,223,radius=10)
    p.icon('solver',877,65,.80)
    p.heading(968,65,'求解者可见')
    p.box(856,93,176,45,WHITE,BLUE)
    p.text(944,115.5,'公开题面')
    p.box(856,159,176,88,WHITE,BLUE)
    p.icon('terminal',944,182,.69)
    p.text(944,211,'公开工作区')
    p.text(944,233,'/case/',15.5,False,GLYPH,mono=True)
    p.arrow('M709 88H744Q753 88 753 98V106Q753 115 763 115H846',850,115)
    p.note(801,96,'展示')
    p.arrow('M709 228H747Q757 228 757 218V213Q757 203 767 203H846',850,203)
    p.note(800,185,'两次构建')
    p.note(799,222,'快照一致',GLYPH,14.9)
    p.end()

    p.start('private-grading')
    p.down(944,266,329)
    p.note(932,297,'答案与最终文件',anchor='end')
    p.box(843,335,202,107,radius=10)
    p.heading(944,359,'只读判分')
    p.box(856,380,176,47,WHITE,BLUE)
    p.text(944,403.5,'校验码与任务结果')
    p.arrow('M709 353H754Q764 353 764 363V393Q764 403 774 403H846',850,403)
    p.note(805,383,'调用')
    p.down(944,448,475)
    p.heading(944,493,'判定与得分')
    p.arrow('M885 493H714',710,493,180,RETURN)
    p.note(802,474,'保存轨迹',FEEDBACK)
    p.end()
    p.save()


def decision():
    p = Plate('03-review', 1060, 356, '独立评审的六项检查与决策优先级',
              '基本条件不满足时在原轮次修复。基本条件通过而质量条件不满足时，要求演化。'
              '六项均通过时可接受。若试解失败的原因不明，可由新会话独立复核同一版本一次。')

    p.start('review-inputs')
    p.stack(25,115,116,('试解记录','脱敏源码','终端观察'))
    p.right(163,115,194)
    p.icon('reviewer',224,115,1.02)
    p.heading(224,165,'独立评审')
    p.right(258,115,289)
    p.end()

    def checks(x, title, labels):
        h = 43+41*len(labels)
        y = 115-h/2
        p.box(x,y,174,h,WHITE,RULE,13,dash='5 5')
        p.heading(x+87,y+21,title)
        for i, label in enumerate(labels):
            yy = y+40+41*i
            p.box(x+11,yy,152,32)
            p.text(x+87,yy+16,label)

    p.start('review-criteria')
    checks(293,'基本条件',('公开线索充分','环境与判分可靠'))
    p.right(474,115,547)
    p.note(510,97,'均通过')
    checks(551,'质量条件',('依赖真实环境','需要关联线索','题面未给步骤','无法绕过推理'))
    p.line('M732 115H808')
    p.note(765,97,'均通过')
    p.end()

    p.start('revision')
    p.icon('author',83,247,1.03)
    p.heading(83,294,'出题模型')
    p.arrow('M380 184V217Q380 230 367 230H121',117,230,180,RETURN)
    p.note(416,202,'未通过',FEEDBACK)
    p.box(192,216,97,28,WHITE)
    p.text(240.5,230,'本轮修复',color=FEEDBACK)
    p.arrow('M638 226V252Q638 265 625 265H121',117,265,180,RETURN)
    p.note(674,244,'未通过',FEEDBACK)
    p.box(277,251,175,28,WHITE)
    p.text(364.5,265,'演化（最多 3 轮）',color=FEEDBACK)
    p.end()

    p.start('accept-or-recheck')
    p.point(808,115)
    p.arrow('M808 115V69Q808 56 821 56H954',958,56)
    p.note(880,38,'证据充分')
    p.icon('pass',989,56)
    p.heading(989,102,'接受')
    p.arrow('M808 115V196Q808 209 821 209H914',918,209)
    p.note(863,190,'试解失败待查')
    p.icon('solver',945,209,.9)
    p.right(972,209,991)
    p.icon('reviewer',1019,209,.9)
    p.heading(982,257,'可复核 1 次')
    p.end()
    p.stages([10,274,767,1050],328,('评审依据','六项检查','接受或复核'))
    p.save()


def sampling():
    p = Plate('04-sampling', 1060, 484, '从一次独立求解到多条监督微调样本',
              '目标提取、规划与执行都会产生对话。每段有效对话导出一条样本，所有样本共享本次尝试的判定。'
              '成功集与失败集合并去重后得到混合集。三套数据各自按相同的来源分组划分训练集和验证集。')

    p.start('independent-attempt')
    p.icon('package',54,54)
    p.heading(54,104,'冻结题包')
    p.right(86,54,155)
    p.note(121,36,'公开副本')
    p.icon('target',186,54)
    p.heading(186,104,'目标提取者')
    p.down(186,125,184)
    p.note(128,153,'目标与约束')
    p.icon('plan',186,213)
    p.heading(186,260,'规划者')
    p.down(171,281,343)
    p.note(133,311,'子任务')
    p.arrow('M201 343V285',201,281,-90,RETURN)
    p.note(247,311,'回传证据',FEEDBACK)
    p.icon('terminal',186,371,1.09)
    p.heading(186,417,'执行者')
    p.end()

    p.start('export-sessions')
    p.line('M223 54H285Q296 54 296 65V349Q296 360 285 360H220M219 213H296')
    p.point(296,213)
    p.point(296,179)
    p.right(296,179,332)
    p.box(336,86,164,186,WHITE,RULE,13,dash='5 5')
    p.heading(418,111,'会话重建')
    for i,s in enumerate(('按角色分会话','逐轮拆分规划','过滤残缺对话')):
        p.box(347,134+i*46,142,34)
        p.text(418,151+i*46,s)
    p.right(506,179,535)
    p.icon('pages',562,179,1.25)
    p.heading(562,227,'对话样本')
    p.note(562,251,'每段一条')
    p.right(220,382,531)
    p.note(390,362,'提交情况与评分结果')
    p.icon('file',562,382,1.38)
    p.heading(562,417,'整题判定')
    p.line('M590 179H594Q605 179 605 190V371Q605 382 594 382H585')
    p.point(605,278)
    p.end()

    p.start('classify-by-attempt')
    p.right(605,278,637)
    p.point(643,278)
    p.arrow('M643 278V65Q643 54 654 54H752',756,54)
    p.note(701,36,'首次通过')
    p.arrow('M643 278V360Q643 371 654 371H752',756,371)
    p.note(705,353,'被拒或未提交')
    for y, s in ((54,'成功集'),(213,'混合集'),(371,'失败集')):
        p.icon('data',786,y)
        p.heading(786,y+47,s)
    p.down(786,121,182)
    p.arrow('M786 340V302',786,298,-90)
    p.note(786,282,'合并去重')
    p.end()

    p.start('shared-split')
    p.line('M814 54H846Q857 54 857 65V360Q857 371 846 371H814M814 213H857')
    p.point(857,213)
    p.right(857,213,927)
    p.icon('gear',964,213)
    p.heading(964,262,'同源分组')
    p.arrow('M964 179V84',964,80,-90)
    p.down(964,283,344)
    for y,s in ((54,'训练集'),(371,'验证集')):
        p.box(899,y-21,130,42,WHITE,BLUE)
        p.text(964,y,s,17)
    p.end()
    p.stages([10,315,627,869,1050],457,('一次独立求解','生成样本','按整题结果归类','划分数据'))
    p.save()


def counts():
    totals = STATS['total']
    n = totals['decisions']
    decisions = [n['accept'], n['evolve'], n['repair']]
    rounds = totals['selected_round']
    assert sum(rounds) == totals['frozen']
    p = Plate('05-results', 1060, 344, '评审决策与冻结版本的分布',
              f'共 {sum(decisions)} 次评审决策，其中 {n["evolve"]} 次要求演化。'
              f'{sum(rounds)} 个冻结题包中，{sum(rounds[1:])} 个来自演化轮次。'
              '两图以各自的总数为分母。')

    def distribution(name, x, labels, values, accent, unit, ico, caption):
        p.start(name)
        base, span = x+76, 292
        total = sum(values)
        for t in range(0,51,10):
            xx = base+span*t/50
            if t:
                p.line(f'M{xx} 21V246','#d3d4d4',1,'3 4')
            p.note(xx,265,f'{t}%',GLYPH,15)
        p.line(f'M{base} 21V246H{base+span}',GREY,1.2)
        for i,(cat,v) in enumerate(zip(labels,values)):
            y = 21+225*(i+.5)/len(labels)
            c = RETURN if i in accent else GREY
            w = span*2*v/total
            p.text(base-15,y,cat,17,anchor='end')
            p.box(base,y-9,w,18,c,radius=0)
            pos = base+w+11
            p.box(pos-3,y-14,126,28,WHITE,radius=0)
            p.text(pos,y,v,17.5,True,anchor='start')
            p.note(pos+len(str(v))*10+4,y,f'{unit}（{100*v/total:.1f}%）',NOTE,16,'start')

        cx = x+260
        p.line(f'M{x+8} 314H{cx-123}M{cx+123} 314H{x+512}',RULE,1.1,'5 5')
        p.head(x+6,314,180,RULE,.8)
        p.head(x+514,314,0,RULE,.8)
        p.icon(ico,cx-91,314,.75)
        p.heading(cx+26,314,f'{caption}（{total} {unit}）')
        p.end()

    distribution('review-decisions',10,['接受','演化','修复'],decisions,{1},
                 '次','reviewer','评审决策')
    distribution('frozen-rounds',530,[f'第 {i} 轮' for i in range(len(rounds))],rounds,
                 set(range(1,len(rounds))),'题','package','入选轮次')
    for x in (10,530,1050):
        p.line(f'M{x} 296v36',RULE,1,'5 4')
    p.save()


def front():
    (FIG/'01-overview.svg').write_text(overview.draw(), encoding='utf-8')


if __name__ == '__main__':
    figures = [('01', front), ('02', package), ('03', decision), ('04', sampling), ('05', counts)]
    for code, draw in figures:
        if not sys.argv[1:] or code in sys.argv[1:]:
            draw()
