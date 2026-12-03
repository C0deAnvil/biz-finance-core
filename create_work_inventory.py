from docx import Document
from docx.shared import Cm, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

OUT=r'E:\System_dev\yecai-new\个人岗位工作梳理.docx'
BLUE='1F4E78'; PALE='F3F7FB'; LINE='D9E2F3'
def cell_border(c):
    tcPr=c._tc.get_or_add_tcPr(); b=tcPr.first_child_found_in('w:tcBorders')
    if b is None: b=OxmlElement('w:tcBorders'); tcPr.append(b)
    for e in ('top','left','bottom','right','insideH','insideV'):
        x=OxmlElement('w:'+e); x.set(qn('w:val'),'single'); x.set(qn('w:sz'),'6'); x.set(qn('w:color'),LINE); b.append(x)
def shade(c,fill):
    sh=OxmlElement('w:shd'); sh.set(qn('w:fill'),fill); c._tc.get_or_add_tcPr().append(sh)
def put(c,txt,bold=False,white=False,center=False,size=9):
    c.text=''; p=c.paragraphs[0]; p.alignment=WD_ALIGN_PARAGRAPH.CENTER if center else WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before=Pt(1); p.paragraph_format.space_after=Pt(1); p.paragraph_format.line_spacing=1.12
    r=p.add_run(txt); r.bold=bold; r.font.name='Microsoft YaHei'; r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei'); r.font.size=Pt(size)
    if white:r.font.color.rgb=RGBColor(255,255,255)
    c.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER; cell_border(c)
def keep_row(row, header=False):
    trPr=row._tr.get_or_add_trPr()
    no_split=OxmlElement('w:cantSplit'); trPr.append(no_split)
    if header:
        repeat=OxmlElement('w:tblHeader'); repeat.set(qn('w:val'),'true'); trPr.append(repeat)
def tbl(doc,heads,rows):
    t=doc.add_table(rows=1,cols=len(heads));t.style='Table Grid';t.alignment=WD_TABLE_ALIGNMENT.CENTER
    for i,x in enumerate(heads): shade(t.rows[0].cells[i],BLUE);put(t.rows[0].cells[i],x,True,True,True,9)
    keep_row(t.rows[0], True)
    for j,row in enumerate(rows):
        new_row=t.add_row(); keep_row(new_row)
        for i,x in enumerate(row):
            c=new_row.cells[i]
            if j%2:shade(c,PALE)
            put(c,x,False,False,i==0 or (len(str(x))<9 and i==len(row)-1),8.6)
    doc.add_paragraph().paragraph_format.space_after=Pt(2)
def p(doc,text,lead=None):
    a=doc.add_paragraph();a.paragraph_format.space_after=Pt(5);a.paragraph_format.line_spacing=1.32
    if lead and text.startswith(lead):
        r=a.add_run(lead);r.bold=True;r.font.name='Microsoft YaHei';r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei');r.font.size=Pt(10.5);a.add_run(text[len(lead):])
    else:a.add_run(text)
    for r in a.runs:r.font.name='Microsoft YaHei';r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei');r.font.size=Pt(10.5)
    return a
def h(doc,text,level=1):
    a=doc.add_heading(text,level);a.paragraph_format.space_before=Pt(11 if level==1 else 7);a.paragraph_format.space_after=Pt(5)
    for r in a.runs:r.font.name='Microsoft YaHei';r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei');r.font.color.rgb=RGBColor(0,0,0)
    return a
def bullets(doc,items):
    for x in items:
        a=doc.add_paragraph(style='List Bullet');a.paragraph_format.space_after=Pt(2);a.paragraph_format.line_spacing=1.15
        r=a.add_run(x);r.font.name='Microsoft YaHei';r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei');r.font.size=Pt(10.2)

d=Document();s=d.sections[0];s.top_margin=Cm(1.8);s.bottom_margin=Cm(1.7);s.left_margin=Cm(2);s.right_margin=Cm(2)
for name,size in [('Normal',10.5),('Title',24),('Heading 1',16),('Heading 2',13)]:
    st=d.styles[name];st.font.name='Microsoft YaHei';st._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei');st.font.size=Pt(size)
f=s.footer.paragraphs[0];f.alignment=WD_ALIGN_PARAGRAPH.CENTER;r=f.add_run('个人岗位工作梳理  |  供工作交接 培训与资源安排使用');r.font.name='Microsoft YaHei';r.font.size=Pt(8);r.font.color.rgb=RGBColor(100,100,100)

a=d.add_paragraph(style='Title');a.alignment=WD_ALIGN_PARAGRAPH.CENTER;a.add_run('个人岗位工作梳理')
a=d.add_paragraph();a.alignment=WD_ALIGN_PARAGRAPH.CENTER;r=a.add_run('覆盖系统建设 平台运营 社交媒体 海外客户开发与出口业务');r.font.name='Microsoft YaHei';r.font.size=Pt(12)
d.add_paragraph()
tbl(d,['项目','说明'],[['文件用途','清晰呈现当前承担的工作范围、工作成果、协作关系和交接重点'],['工作定位','连接企业数字化建设、国内外线上获客、客户转化与出口交付的综合型岗位'],['使用场景','岗位交接、新人培训、例会汇报、工作量评估与优先级协调'],['维护原则','平台名称、具体产品、数据指标、责任边界发生变化时及时更新']])
p(d,'本岗位不是单一的 ERP 开发或运营岗位，而是围绕“获取客户、促成业务、保障交付、沉淀数据、提升效率”承担多条相互连接的工作线。系统建设为经营和协同提供底座，平台与社媒运营负责持续获取线索，海外客户开发负责推进商机，出口报关负责保障订单履约。')
d.add_page_break()

h(d,'一 工作全景与主线关系')
p(d,'当前工作可归为六个相互衔接的责任模块。每一模块既有独立产出，也会为其他模块提供信息、线索或流程支撑。')
tbl(d,['工作模块','核心目标','主要产出','与其他工作的连接'],[
['ERP 系统建设与维护','将业务流程、数据与权限沉淀到系统中','需求梳理、功能设计、开发测试、上线支持、问题闭环','承接订单、采购、库存、生产、质检、财务等经营数据'],
['国内平台运营','提升国内平台的曝光、询盘与转化效率','商品与店铺维护、内容/活动运营、数据复盘、线索处理','向销售或客户开发提供有效商机和市场反馈'],
['国外平台运营','扩大海外市场触达并获取稳定询盘','英文内容、产品页面、平台规则执行、询盘响应、数据优化','为海外客户开发持续提供线索来源'],
['社交媒体运营','建立品牌曝光、专业信任与互动触点','账号内容、短图文/视频、互动维护、私信线索、传播数据','把内容流量转为平台访问、询盘或客户资料'],
['海外客户开发','将线索推进为可跟进的客户与订单机会','客户筛选、开发信、报价沟通、跟进记录、客户档案','承接平台和社媒线索，并将客户信息回流系统'],
['出口报关与履约协同','保障出口订单合规、及时、可追溯地交付','单证准备、报关协同、进度跟踪、异常处理、资料归档','与客户承诺、订单、物流、收款和系统数据保持一致']])
h(d,'二 工作闭环')
p(d,'线上运营并非只追求曝光。更完整的闭环是：内容与商品呈现带来访问和询盘，客户开发完成筛选与沟通，成交后由订单、库存、物流与报关保障履约，履约数据再反馈到系统、平台和内容策略中。')
tbl(d,['阶段','对应工作','关键判断'],[['获客','国内外平台运营、社交媒体运营','目标客户是否看见、理解并愿意留下线索'],['转化','海外客户开发、报价与跟进','线索是否真实、需求是否匹配、成交机会是否提升'],['履约','ERP 协同、出口报关、物流进度跟踪','订单、货物、单证、时间节点是否一致'],['复盘','平台数据、客户反馈、系统经营数据','哪些渠道、内容、产品和客户更值得投入']])
d.add_page_break()

h(d,'三 具体职责梳理')
h(d,'1 ERP 系统建设与业务数字化',2)
tbl(d,['工作事项','具体内容','交付或验证标准'],[
['业务需求梳理','与销售、采购、库存、生产、质检、财务及管理角色沟通，明确现状、痛点、规则、例外场景和验收口径。','形成清晰的需求说明、流程或任务拆解。'],
['系统设计与开发','围绕主数据、订单、库存、生产、质检、财务、审批、权限和经营分析完成页面、接口、服务与数据模型建设。','功能符合业务规则，关键数据真实落库。'],
['测试与问题闭环','复现问题，区分页面、接口、服务、数据与权限原因，完成修复与回归。','问题单有复现步骤、证据、原因、处理结果和回归记录。'],
['上线与使用支持','处理用户操作疑问，观察流程是否符合实际，持续优化提示、状态和权限。','用户能按正确角色和步骤完成业务闭环。'],
['文档与知识沉淀','维护需求说明、快速上手、流程说明、测试记录和培训资料。','后续人员可以理解当前规则并安全接手。']])
h(d,'2 国内外平台运营',2)
tbl(d,['工作事项','具体内容','交付或验证标准'],[
['店铺与商品呈现','维护企业/店铺基础信息、产品资料、图片、标题、描述、规格、关键词和询盘入口。','内容准确、一致、可被目标客户理解和检索。'],
['运营计划执行','围绕平台活动、上新、优化、内容发布、促销或重点产品进行安排与执行。','有计划、有执行记录、有节点复盘。'],
['询盘与线索承接','及时查看站内信、询盘和客户留言，完成分类、响应、分配或跟进。','重要线索不遗漏，客户资料可追溯。'],
['数据监测与优化','关注曝光、访问、点击、询盘、转化、客户来源、产品表现和投入产出。','发现低效环节并形成明确优化动作。'],
['平台规则与风险控制','遵守内容、商品、广告、账号和交易规则，处理预警、限制或异常。','账号稳定、资料合规、风险可控。']])
d.add_page_break()

h(d,'3 社交媒体运营',2)
tbl(d,['工作事项','具体内容','交付或验证标准'],[
['账号定位与内容规划','明确受众、内容主题、产品价值、发布节奏和内容形式。','内容与品牌、产品和目标客户保持一致。'],
['内容制作与发布','组织图文、短视频、案例、产品应用、企业能力和行业信息等内容。','按计划发布，信息真实、表达专业、联系方式清晰。'],
['互动与私信管理','回复评论、私信和互动信息，识别潜在客户并进入跟进流程。','互动及时，线索能被记录和转交。'],
['传播数据复盘','分析触达、互动、访问、私信、线索等数据，比较内容表现。','保留月度或阶段复盘，指导下一轮选题和投放。']])
h(d,'4 海外客户开发',2)
tbl(d,['工作事项','具体内容','交付或验证标准'],[
['客户筛选与建档','基于行业、产品匹配度、市场、规模、采购需求和信用线索筛选目标客户。','客户信息结构化，来源与判断依据可追溯。'],
['开发触达','通过平台、社媒、邮件、即时通信或其他合规渠道进行初次联系和持续触达。','沟通内容有针对性，避免重复、无效或不合规触达。'],
['需求确认与报价协同','了解客户用途、规格、数量、包装、贸易条款、交期、付款方式与合规要求。','需求完整，报价前置条件清楚。'],
['跟进推进','按客户阶段跟进样品、报价、谈判、订单、付款和复购机会。','每次跟进有时间、结论、下一步和责任人。'],
['客户关系维护','向已合作客户持续提供产品、交付、售后或新品信息，收集反馈。','客户反馈形成可用信息并回流运营与系统优化。']])
h(d,'5 出口报关与交付协同',2)
tbl(d,['工作事项','具体内容','交付或验证标准'],[
['出口资料准备','按订单、产品和目的地要求准备或核对合同、发票、装箱单、申报要素及相关资料。','单据内容一致、完整、可追溯。'],
['报关协同','与货代、报关行、仓库、业务和客户协调报关资料、申报节点和问题处理。','报关节点清晰，异常及时闭环。'],
['物流与交付跟踪','关注备货、出运、清关、到港/签收等节点，必要时向客户同步。','客户承诺与实际进度一致，风险尽早识别。'],
['资料归档与复盘','归集出口单证、物流信息、异常记录和客户反馈。','后续查询、对账、审计或客户沟通可快速定位。']])
h(d,'四 工作节奏与优先级')
tbl(d,['周期','重点工作','建议形成的记录'],[
['每日','查看平台询盘和社媒互动；推进重点客户；处理出口节点；响应系统故障或业务阻塞。','线索跟进记录、异常清单、当日处理结果。'],
['每周','更新平台/社媒内容计划；复盘线索与客户进度；梳理系统需求和问题优先级；核对近期出口订单节点。','周计划、客户推进表、问题优先级清单。'],
['每月','复盘渠道与内容效果；盘点客户开发漏斗；汇总系统迭代成果和业务改进；整理出口业务异常与经验。','月度运营复盘、客户开发复盘、系统工作总结。']])
h(d,'优先级判断原则',2)
bullets(d,['先保障对外承诺和业务连续性：紧急客户回复、出货/报关节点、系统阻塞问题优先。','再处理具有明确转化价值的事项：高质量询盘、重点客户、重点产品和高潜力渠道。','系统建设按业务影响、风险、使用频率和实施成本排序，避免只做展示性工作。','运营工作必须留出复盘与优化时间，避免长期只发布、不沉淀、不迭代。'])
h(d,'五 协作界面与交接重点')
tbl(d,['协作对象','需要对齐的信息','交接重点'],[
['销售与客户开发','客户需求、报价、订单进度、回款与客户反馈','客户当前阶段、最近沟通、下一步动作、风险事项'],
['采购 库存 生产 质检','供货能力、库存、交期、产品规格、质量与出货准备','订单关联、关键状态、异常原因和责任人'],
['财务与管理','收付款、成本/利润关注点、审批、经营数据','数据口径、待确认决策、重要经营风险'],
['货代与报关行','单证、申报要素、货物信息、时间节点和异常','资料版本、节点状态、联系人、处理时限'],
['技术与系统用户','需求背景、业务规则、权限、复现步骤和验收场景','变更范围、测试证据、上线注意事项与回滚方案']])
section_six=h(d,'六 后续细化清单',2); section_six.paragraph_format.keep_with_next=True
intro_six=p(d,'本梳理用于先建立岗位全景。后续可按实际情况补充各国内外平台名称、账号矩阵、主要国家/市场、产品线、客户分层标准、单证责任边界、固定报表和考核指标，使其成为可直接用于交接和培训的岗位说明书。'); intro_six.paragraph_format.keep_with_next=True
tbl(d,['待补充字段','实际内容或链接位置'],[
['国内平台与店铺名称',''],['国外平台与站点名称',''],['社交媒体账号矩阵',''],['主要国家或目标市场',''],['重点产品线与目标客户',''],['客户分层与跟进频率',''],['固定运营报表与数据口径',''],['出口单证与协作责任边界',''],['当前最紧急的工作事项','']])
d.core_properties.title='个人岗位工作梳理';d.core_properties.author='岗位负责人';d.save(OUT);print(OUT)
