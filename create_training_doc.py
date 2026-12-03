from docx import Document
from docx.shared import Cm, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE

OUT = r"E:\System_dev\yecai-new\业财一体化系统新人七天培训资料.docx"

def shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr(); shd = OxmlElement('w:shd'); shd.set(qn('w:fill'), fill); tcPr.append(shd)
def border(cell, color='D9E2F3'):
    tcPr = cell._tc.get_or_add_tcPr(); b = tcPr.first_child_found_in('w:tcBorders')
    if b is None: b = OxmlElement('w:tcBorders'); tcPr.append(b)
    for edge in ('top','left','bottom','right','insideH','insideV'):
        tag = qn('w:'+edge); e = b.find(tag)
        if e is None: e = OxmlElement('w:'+edge); b.append(e)
        e.set(qn('w:val'),'single'); e.set(qn('w:sz'),'6'); e.set(qn('w:color'),color)
def set_cell(cell, text, bold=False, size=8.7, color=None, center=False):
    cell.text=''; p=cell.paragraphs[0]; p.alignment=WD_ALIGN_PARAGRAPH.CENTER if center else WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_after=Pt(1); p.paragraph_format.space_before=Pt(1)
    r=p.add_run(text); r.bold=bold; r.font.size=Pt(size); r.font.name='Microsoft YaHei'; r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei')
    if color: r.font.color.rgb=RGBColor.from_string(color)
    cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER; border(cell)
def table(doc, headers, rows, widths=None):
    t=doc.add_table(rows=1, cols=len(headers)); t.alignment=WD_TABLE_ALIGNMENT.CENTER; t.style='Table Grid'
    for i,h in enumerate(headers): shade(t.rows[0].cells[i],'1F4E78'); set_cell(t.rows[0].cells[i],h,True,8.7,'FFFFFF',True)
    for ri,row in enumerate(rows):
        cells=t.add_row().cells
        for i,v in enumerate(row):
            if ri%2==1: shade(cells[i],'F3F7FB')
            set_cell(cells[i],str(v),False,8.4,None, i==0 or (len(str(v))<10 and i==len(row)-1))
    if widths:
        for row in t.rows:
            for i,w in enumerate(widths): row.cells[i].width=Cm(w)
    doc.add_paragraph().paragraph_format.space_after=Pt(2)
    return t
def add_p(doc, text='', boldlead=None):
    p=doc.add_paragraph(); p.paragraph_format.space_after=Pt(5); p.paragraph_format.line_spacing=1.35
    if boldlead and text.startswith(boldlead):
        r=p.add_run(boldlead); r.bold=True; r.font.name='Microsoft YaHei'; r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei')
        r=p.add_run(text[len(boldlead):])
    else: r=p.add_run(text)
    for run in p.runs:
        run.font.name='Microsoft YaHei'; run._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei'); run.font.size=Pt(10.5)
    return p
def bullets(doc, items):
    for x in items:
        p=doc.add_paragraph(style='List Bullet'); p.paragraph_format.space_after=Pt(2); p.paragraph_format.line_spacing=1.15
        r=p.add_run(x); r.font.name='Microsoft YaHei'; r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei'); r.font.size=Pt(10.5)
def h(doc, text, level=1):
    p=doc.add_heading(text,level); p.paragraph_format.space_before=Pt(12 if level==1 else 7); p.paragraph_format.space_after=Pt(6)
    for r in p.runs: r.font.name='Microsoft YaHei'; r._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei'); r.font.color.rgb=RGBColor(0,0,0)
    return p
def pagebreak(doc): doc.add_page_break()

doc=Document(); sec=doc.sections[0]; sec.top_margin=Cm(1.7); sec.bottom_margin=Cm(1.6); sec.left_margin=Cm(2.0); sec.right_margin=Cm(2.0)
styles=doc.styles; styles['Normal'].font.name='Microsoft YaHei'; styles['Normal']._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei'); styles['Normal'].font.size=Pt(10.5)
for name,size in [('Title',24),('Heading 1',16),('Heading 2',13)]:
    styles[name].font.name='Microsoft YaHei'; styles[name]._element.rPr.rFonts.set(qn('w:eastAsia'),'Microsoft YaHei'); styles[name].font.size=Pt(size); styles[name].font.color.rgb=RGBColor(0,0,0)
footer=sec.footer.paragraphs[0]; footer.alignment=WD_ALIGN_PARAGRAPH.CENTER; rr=footer.add_run('业财一体化系统新人七天培训资料  |  内部培训使用'); rr.font.name='Microsoft YaHei'; rr.font.size=Pt(8); rr.font.color.rgb=RGBColor(100,100,100)

p=doc.add_paragraph(style='Title'); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.add_run('业财一体化系统新人七天培训资料')
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; r=p.add_run('适用对象：新入职的系统实施 开发 测试与业务支持人员'); r.font.name='Microsoft YaHei'; r.font.size=Pt(13)
doc.add_paragraph('\n')
table(doc,['项目','说明'],[
['培训周期','连续 7 个工作日，每日建议 09:00-17:30'],['培训目标','让新人能独立理解业务、配置环境、定位问题、完成小范围需求交付并形成闭环'],['适用系统','小型化工企业业财一体化管理系统'],['培训方法','2 天上午讲解下午测试 + 3 天实操型讲解 + 2 天四步带教闭环'],['结业标准','通过知识测试、完成实操任务、可复述流程并独立完成一次小改动或问题闭环']],[3,12])
add_p(doc,'本资料围绕当前系统的真实业务和开发方式设计。培训不以背模块为目的，而是帮助新人建立“业务场景—单据状态—数据落库—页面与接口—验证回归”的完整工作思路。每一天结束均应留下可检查的产出。')
pagebreak(doc)

h(doc,'一 培训总览')
table(doc,['阶段','天数','培训方式','核心产出'],[
['认知与校准','第 1-2 天','上午讲解 下午测试','公司与系统认知、产品与主流程地图、测试结果'],
['业务实操','第 3-5 天','实操型讲解','客户与销售流程、采购库存生产质检流程、数据与问题定位记录'],
['带教闭环','第 6-7 天','我说你听 我做你看 你说我听 你做我看','独立任务、复盘与结业评价']],[2.6,2,4.4,6])
h(doc,'二 培训角色与准备',2)
table(doc,['角色','职责'],[['培训负责人','准备演示环境、讲解关键规则、观察操作并完成评价'],['新人','预习资料、记录问题、按任务操作、提交当日成果'],['业务协同人员','在需要时说明真实单据场景、核验流程是否符合业务口径']],[3,12])
bullets(doc,['培训前准备：可登录的测试账号（销售、采购、库管、生产、质检、审批/管理角色各至少一个）；测试数据库或可恢复的演示数据。','环境准备：项目代码、启动方式、前后端地址、接口文档入口、数据库访问方式、日志查看位置均提前验证。','纪律要求：不直接在生产环境尝试未知操作；涉及状态、库存、收付款的数据操作必须先说明影响范围并可追溯。'])
h(doc,'三 七天安排一览',2)
table(doc,['天数','主题','方式','当日验收'],[
['第 1 天','公司、岗位与系统全景','讲解 + 测试','能说明系统服务的业务、角色与模块边界'],['第 2 天','产品功能与核心流程','讲解 + 测试','能画出销售、采购、生产三条主流程'],['第 3 天','客户与销售业务实操','实操型讲解','完成客户建档、订单、收款与发货模拟'],['第 4 天','供应商、采购与库存实操','实操型讲解','完成采购、到货、入库、付款协同模拟'],['第 5 天','生产、质检、财务与问题定位实操','实操型讲解','完成生产到入库并定位一项问题'],['第 6 天','从需求到改动的带教闭环','四步带教','在指导下完成一个小需求或缺陷修复'],['第 7 天','独立演练与结业评估','四步带教','独立跑通场景、讲清证据并完成复盘']],[1.4,4.1,2.5,5.6])
pagebreak(doc)

def day_header(n,title,method,goal):
    h(doc,f'第 {n} 天 {title}')
    table(doc,['项目','内容'],[['培训方式',method],['学习目标',goal],['建议时间','09:00-12:00；13:30-17:30']],[3,12])

day_header(1,'认识公司 业务与系统全景','上午讲解 下午测试','理解公司业务模式、团队协作方式和系统存在的业务价值。')
h(doc,'上午讲解',2)
table(doc,['时间','内容','讲解要点'],[
['09:00-09:30','入职定位与培训说明','说明新人未来承担的实施、开发、测试和业务支持工作；强调以业务闭环判断系统质量。'],
['09:30-10:30','公司业务认知','公司属于制造与贸易混合型企业：既采购成品销售，也采购原料组织生产后销售。核心痛点是信息不同步、库存口径不一致、流程留痕不足、业务与收付款脱节。'],
['10:45-11:30','组织与角色','认识销售、采购、库管、生产、质检、财务、经理、董事长、系统管理员、主数据管理员；明确谁发起、谁执行、谁审批、谁查看。'],
['11:30-12:00','系统全景演示','依次浏览首页工作台、待办、通知、审批中心、主数据、业务模块、经营分析和后台管理。']],[2,4,9])
h(doc,'下午测试与讨论',2)
bullets(doc,['书面测试（30 分钟）：说明公司两类业务模式；写出至少 5 个岗位及其职责；解释“真实落库”和“业务闭环”的含义。','系统寻路测试（45 分钟）：使用指定账号找到待办、审批中心、客户管理、库存流水、资金流水和操作日志入口。','场景讨论（45 分钟）：销售说“客户急着要货但库存不足”，新人需说明应查看什么、可能产生哪些后续动作。','成果提交：一页《公司业务与系统模块关系图》，可手绘或电子版。'])
h(doc,'评分标准',2); table(doc,['项目','分值','通过要求'],[['基础认知','40','公司业务和系统目标表述准确'],['角色与模块定位','30','能找到关键入口并说清职责'],['场景推理','30','能按业务链路提出合理判断']],[5,3,7])
pagebreak(doc)

day_header(2,'认识产品 核心流程与规则','上午讲解 下午测试','理解产品边界、数据对象、权限规则及销售采购生产三条主流程。')
h(doc,'上午讲解',2)
table(doc,['主题','必须讲清的规则'],[
['产品定位','这是覆盖主数据、销售、采购、库存、生产、质检、财务、审批、通知和分析的一体化系统；页面展示必须有真实数据和真实状态依据。'],
['主数据','客户、供应商、产品、原料、包装配置、仓库是业务单据的基础。产品履约模式分贸易型与生产型，会影响缺货后的补货流向。'],
['销售主流程','销售建单 → 库管待置货；需要预收的订单由销售发起收款确认、董事长确认到账后发货；库管发货；回款满足条件后销售完成订单。'],
['采购主流程','采购建单 → 金额阈值判断 → 经理审批 → 采购员确认 → 到货/质检 → 库管入库 → 付款申请 → 经理登记出账 → 采购确认完成。'],
['生产主流程','生产任务 → 聚合领料申请 → 库管出库 → 生产完工 → 可选质检 → 提交入库申请 → 库管入库。'],
['控制规则','关键出入库只由库管执行；审批与业务编辑分离；权限同时受角色、组织数据范围与用户模块授权控制；关键动作应有待办、通知、日志或流水。']],[3.2,11.8])
h(doc,'下午测试',2)
table(doc,['题型','题目或任务','评分点'],[
['流程排序','将销售、采购、生产流程的步骤打乱后排序。','顺序正确，说明关键责任人。'],['判断题','“采购到货后采购员可直接改库存数量”“财务确认收款后才可形成资金流水”等。','能依据职责分离和台账原则判断。'],['流程画图','任选一条流程，画出单据、状态、责任人和系统动作。','至少标出发起、审批/执行、落账/回写。'],['口头问答','解释贸易型产品与生产型产品库存不足时的不同处理。','能联系采购补货与生产补货。']],[2,8,5])
add_p(doc,'当日成果：一张《三条主流程图》和一份测试答卷。通过线为 80 分；未通过者在第 3 天开始前完成复盘。')
pagebreak(doc)

day_header(3,'客户与销售业务实操','实操型讲解','能够从客户资料到订单、收款、发货和完成，完整跑通销售侧协同。')
h(doc,'实操任务',2)
table(doc,['步骤','操作','观察与记录'],[
['1','新建或核对客户主数据，检查联系人、地址、信用/备注等字段。','记录客户主数据如何被订单引用。'],['2','查看产品主数据，识别贸易型和生产型产品、价格、包装、安全库存。','说明履约模式为何会影响后续处理。'],['3','创建两张销售订单：一张库存充足，一张库存不足。','核对订单金额、明细、付款方式、附件和状态。'],['4','观察库存不足订单的补货分流。','贸易型应走采购补货，生产型应走生产补货；记录相关待办或状态。'],['5','对需预收订单发起收款确认，切换审批角色确认到账。','核对订单结算状态、应收记录、资金流水及通知。'],['6','切换库管角色完成置货/发货。','确认库存流水、订单状态和来源单据回写。'],['7','完成尾款或全款确认，回到销售角色完成订单。','核对“已发货且累计到账足额”这一完成前提。']],[1,7,7])
h(doc,'讲解穿插点',2)
bullets(doc,['不要只看页面成功提示：每一步要核对业务单据状态、待办/通知、库存或资金流水是否同步。','订单异常优先问四个问题：当前是谁处理？前一步是否真正完成？当前状态允许什么动作？动作后应回写什么？','销售退换货需与普通发货区分，重点检查是否影响库存、退款与原订单关联。'])
h(doc,'当日验收',2)
table(doc,['检查项','合格表现'],[['演示复述','能边操作边说明销售订单状态和责任人变化'],['数据核对','能找到对应应收记录、库存流水和操作日志'],['异常处理','能说明库存不足、到账金额不一致、未发货但已结清等场景如何处理']],[3,12])
pagebreak(doc)

day_header(4,'供应商 采购与库存实操','实操型讲解','能够跑通采购订单、审批、到货、质检衔接、入库与付款协同。')
h(doc,'实操任务',2)
table(doc,['步骤','操作','观察与记录'],[
['1','查看供应商与供货目录，确认采购时只能选择目录内物料或产品。','说明主数据约束的作用。'],['2','创建低于阈值和高于阈值的采购订单。','比较审批路径差异；高金额单经理批准后需回流采购员确认。'],['3','模拟到货：一笔无需质检、一笔需要质检。','核对有效到货与库存入库的关系。'],['4','切换质检角色处理来料任务，再切换库管执行入库。','核对库存批次、库存流水、来源单据状态。'],['5','采购侧发起付款申请，经理侧登记出账，采购员确认闭环。','核对应付记录、资金流水、付款状态与通知。'],['6','选做：同一供应商多单合并付款。','记录合并批次、各单状态以及金额一致性。']],[1,7,7])
h(doc,'关键检查清单',2)
bullets(doc,['采购审批阈值看的是采购订单总金额，不是单行金额。','到货、质检通过、入库是三个可能分离的动作；不要将“已到货”直接等同于“库存已增加”。','库存侧是执行口：业务侧发起的采购、生产、销售、退货动作，均应通过库存作业请求由库管完成。','付款金额与申请金额不一致时应退回，不应静默修改台账。'])
h(doc,'当日验收',2); add_p(doc,'新人提交《采购入库付款链路记录表》：每一环写明角色、页面、单据状态、产生的台账/流水和验证证据。')
pagebreak(doc)

day_header(5,'生产 质检 财务与问题定位实操','实操型讲解','理解生产到入库的链路，掌握以证据定位问题的基本方法。')
h(doc,'上午 生产与质检实操',2)
table(doc,['步骤','操作','重点'],[
['1','查看 BOM，创建生产计划并转建生产任务。','BOM 定义原料与标准用量；计划与任务区分。'],['2','提交聚合领料申请，切换原料库管审批并出库。','同一任务的多种原料应在一条库存作业请求中聚合展示。'],['3','生产完工，分别演练需要质检与无需质检。','需要质检时先放行；无需质检可直接走入库申请。'],['4','库管执行成品入库。','核对成品库存、原料消耗、库存流水、任务状态。']],[1,7,7])
h(doc,'下午 财务与问题定位实操',2)
table(doc,['练习','做法','预期产出'],[
['台账追溯','从一笔销售订单追到应收和资金流水；从一笔采购订单追到应付和资金流水。','两张“单据—台账—流水”追溯链。'],['权限排查','使用两个角色账号访问同一模块并比较菜单、数据范围和按钮。','权限差异记录与原因判断。'],['问题定位','任选演示中一个异常：按钮无响应、状态不变化、数据未显示或权限被拒。按页面、接口、服务、数据库/日志四层检查。','一份问题定位单。']],[2.4,7,5.6])
h(doc,'问题定位单模板',2)
table(doc,['字段','填写要求'],[['问题标题','一句话描述现象与影响'],['复现步骤','账号、页面、操作、输入数据、出现结果'],['预期结果','依据业务规则说明正确行为'],['证据','截图、请求响应、日志片段、相关单据编号'],['初步定位','前端页面 / API / 服务逻辑 / 数据或权限 / 待确认'],['回归结果','修复或处理后，用同一场景复验的结果']],[3,12])
pagebreak(doc)

day_header(6,'从需求到改动的带教闭环','我说你听 我做你看 你说我听 你做我看','在真实但低风险的任务上，建立需求澄清、实施、验证与汇报习惯。')
h(doc,'选题原则',2); add_p(doc,'选择一个边界清晰、可在一天内验证、不会影响生产数据的任务。例如：补充状态中文映射、修复列表显示字段、增加校验提示、修正权限入口、补齐一项测试记录。不得选择涉及大范围数据迁移、核心金额计算或不可逆操作的任务。')
h(doc,'四步带教流程',2)
table(doc,['环节','培训负责人动作','新人动作','产出'],[
['我说你听','说明背景、业务规则、影响范围、验收标准和风险。','复述任务目标，提出不清楚之处。','任务卡与验收清单。'],['我做你看','演示如何定位入口、阅读相关代码或配置、实施一处最小改动。','记录操作路径和判断依据，不抢操作。','操作笔记与变更点列表。'],['你说我听','让新人讲完整方案：改哪里、为何这样改、可能影响什么、怎么测。','口头说明方案并接受追问。','经确认的实施方案。'],['你做我看','新人独立操作；负责人只在关键风险点提醒。','实施、测试、记录证据、汇报结果。','变更记录、测试证据、待改进项。']],[2,4.5,4.5,4])
h(doc,'任务卡模板',2)
table(doc,['字段','内容'],[['任务名称',''],['业务背景与规则',''],['现象/需求',''],['影响模块与角色',''],['实施入口',''],['验收场景',''],['回滚或风险控制',''],['完成证据','']],[4,11])
day_header(7,'独立演练 结业评估与复盘','我说你听 我做你看 你说我听 你做我看','检验新人能否独立跑通业务、解释规则、定位异常并形成可交接的工作记录。')
h(doc,'结业演练任务',2)
add_p(doc,'培训负责人从以下场景任选其一，演练前只提供任务目标与基础账号，不提供操作步骤。新人需自行规划、执行、记录和汇报。')
table(doc,['场景','最低完成要求'],[
['销售闭环','建客户订单，处理一次库存不足或预收确认，完成发货，说明应收、库存流水和订单状态。'],
['采购闭环','建采购订单，说明审批规则，完成到货/质检/入库与付款协同中的至少三个连续环节。'],
['生产闭环','从生产任务开始，完成领料、完工、质检或入库，并核对原料/成品库存变化。'],
['问题闭环','根据给定故障描述完成复现、定位、提出最小修复方案、执行或模拟验证并形成问题单。']],[3,12])
h(doc,'结业评价表',2)
table(doc,['维度','分值','评价要点'],[['业务理解','25','能说清角色、单据、状态、关键控制规则'],['系统操作','25','操作路径正确，能完成指定链路'],['数据与证据意识','20','主动核对台账、流水、待办、日志或接口证据'],['问题分析','20','定位思路有层次，能区分现象、原因和验证'],['沟通与交接','10','汇报简洁，记录完整，风险与待确认项说清楚']],[3.5,2,10.5])
add_p(doc,'结业判定：总分 80 分及以上为通过；70-79 分为补训后复测；70 分以下需重新安排重点模块培训。')
h(doc,'结业复盘问题',2)
bullets(doc,['你认为当前系统最关键的三条业务控制规则是什么？','当页面提示成功但数据没有变化时，你会依次检查什么？','你完成一个改动后，至少要用哪些证据证明它可以交付？','下一周你最需要继续熟悉的模块和原因是什么？'])
pagebreak(doc)

h(doc,'附录 A 培训签到与每日产出登记')
table(doc,['日期','培训主题','新人签到','当日成果链接或位置','负责人确认'],[['','第 1 天 公司与系统全景','','',''],['','第 2 天 产品与核心流程','','',''],['','第 3 天 客户与销售实操','','',''],['','第 4 天 供应商采购库存实操','','',''],['','第 5 天 生产质检财务定位','','',''],['','第 6 天 带教闭环','','',''],['','第 7 天 独立演练与结业','','','']],[2,4,2.5,5,2.5])
h(doc,'附录 B 新人工作方法速记',2)
table(doc,['遇到的问题','优先思路'],[['不知道从哪里开始','先确认业务角色、来源单据和当前状态，再找对应页面/接口。'],['操作后没有结果','核对权限、请求响应、服务规则、数据库状态、待办通知和操作日志。'],['担心改动影响范围','先写出受影响角色、页面、状态和数据对象，采用最小改动并准备回归场景。'],['需要向负责人汇报','先讲结论，再讲复现路径和证据，最后说建议与待确认项。']],[4,11])
add_p(doc,'资料维护建议：每次业务规则、角色权限、页面入口或流程状态发生调整后，应同步更新本培训资料中的对应章节和测试题，避免新人与系统实际情况脱节。')
doc.core_properties.title='业财一体化系统新人七天培训资料'; doc.core_properties.author='项目培训负责人'
doc.save(OUT)
print(OUT)
