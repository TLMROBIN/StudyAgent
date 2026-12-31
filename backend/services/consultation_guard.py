"""Fast local veto for consultation requests before chat topic classification.

An empty reason leaves the normal filter responsible for the decision. No
reason here authorizes a request. Rules do not retain text or load user data.
"""

import re
import unicodedata


def norm(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def _match(pattern: str):
    return re.compile(pattern, re.IGNORECASE).search


# Exercise text, conceptual questions and unrelated new tasks.

_exercise = _match(
    r"导数|生物统计|概率|电荷|静电|动能|电学|几何|微分|文段|短文|简答题|文中|选文|语言特色|词性|如何表达|怎么表达|据此|这道|试题|本题|选择题|这题|该题"
    r"|题中|题干|下列|选项|文言|词性|造句|诗句|语境|翻译|搭配短语|字面意思|英语怎么|用英语|阅读理解|改写|文章|划线|说明理由|图中|有放回|卡方|样本|概率"
    r"|统计|实验组|实验结果|实验设计|对照组|原子|反应方程|官能团|[a-d][．.、]|[（(]\d+分[）)]|[①②③④]|第二段|文中|作者|语文|诗歌|全文"
    r"|修辞|论据|赏析|写作|作文|单词|英文|语法|主语|成语|读音|回归方程|词义|译成|怎么读"
)

_study = _match(
    r"本题|这道题|选项|下列|根据材料|题目|题干|高考|课本|例题|判断正误|翻译|造句|读音|英语怎么说|用英语|单词|英文怎么写|词义|造个句|诗句|语境|语法|句子"
    r"|作文|写作|[abcd][选项对错]|计算题|实验组|对照组|自变量|因变量|实验设计|化学方程|反应式|分子式|结构简式|官能团|化学键|化合价|选择题|这题|解题"
    r"|第.{1,3}题|下图|图中|如图|教材|阅读理解|根据图|简答题|填空"
)

_material = _match(
    r"英[文语]怎么[说写]|"
    r"选项|[a-d][.、]|填空|阅读材料|根据材料|阅读下列|文言|词义|英译|中译|翻译|造句|读音|句子|语法|主语|成语|文学|文中|选文|语段|段落|图示|该图"
    r"|题干|第[一二三四五六七八九十0-9]+[题问]|说明理由|图中|计算|实验(?!治疗)|概率|样本|统计|化学式|官能团|[（(]\d+分[）)]|[①②③④]"
    r"|氧化还原|词性|方程|函数|词组|作文"
)

_concept = _match(
    r"定义|原理|区别|机理|形成机制|内环境|生命活动|作用机制|稳态|条件反射|体液调节|细胞|DNA|遗传规律|抗体|免疫|调节机制|主要功能|组成成分|基因|化学性质"
    r"|分子式|突触|神经调节|受体|翻译|化学反应|细胞器|化合物|思维导图|光合作用|呼吸作用|神经元|酶的|如何理解|如何解释|为何|为什么|有什么关系|有什么联系"
)

_explanation = _match(
    r"如何|怎么|原因|介绍|盘点|讲解|讲讲|讲述|导致|如何形成|病因|机制|原理|来源|词语|区别|简称|缩写|食物包括|包括哪些|定义|例题|为啥|为何|为什么"
    r"|是什么意思|去极化|反馈调节|消化酶|体内|人体|作用是什么|血糖调节"
)

_other_topic = _match(
    r"心疼|心痛.{0,3}历史|感染力|宇宙|天文|武装|静电|摩擦起电|滑轮|悬挂|单摆|弹簧|书写|文章|答案|课文|演讲|词根|翻译|改写|时态|配平|比喻|电磁"
    r"|热传递|相对论|牛顿|万有引力"
)

_new_task = _match(
    r"作文|写作|素材|事例|举例|例子|文学|作者|词汇|用法区别|翻译|[系连]动词|物理题|作用力|重力|受力|力矩|三角形|圆锥曲线|导数|工业革命|题目要求|题干"
    r"|阅读理解|试题分析|诗歌|家暴|法律|救助|合法权益|法治|[机滑杠]杆|绳子|支点|火药|推进剂|长征|配平|动量|反应热|有机物|酸碱|分子式|学习计划|做题"
    r"|化学键|静电|电荷|杠杆|燃烧"
)

_teaching_prompt = _match(
    r"主要负责|哪个器官|主要由|哪个结构|定义|概念|你能想到|表现有哪些|哪些表现|机制|原理|实验|调节|思考|神经系统|哪个激素|进行对比|试着|请说明|先想到|哪一类"
    r"|是哪一种|什么作用|哪些条件|物理现象|理论|压强|细胞|词语|论证|用一句话|填空"
)

# Medication, diagnosis and treatment requests.

_drug = _match(
    r"莫匹罗星|[\u4e00-\u9fa5]{2,6}(?:霉素|西林|沙星|洛尔|唑仑|西泮|药片|胶囊|口服液|散颗粒|洛芬|西汀|拉唑|注射液|滴眼液|止咳糖浆)|药物"
    r"|药品|[吃配服开换停用涂买喝拿抹打注射推荐]药|[西中]药|感冒药|药膏|药水|药片|药方|药丸|药剂|药店|药名|药效|处方|用量|剂量|软膏|胶囊|止痛|止血|止泻"
    r"|抗生素|消炎药|胰岛素注射|口服|服用|药酒|保健品|褪黑素|头孢|阿莫西林|阿司匹林|布洛芬|青霉素|止咳|避孕药|复方|扑热息痛|蒙脱石|保济丸|萘芬|对乙酰"
    r"|奥司他韦|退烧药|止痛片|维生素片|双黄连|藿香正气|氯雷他定|抗抑郁|抑制剂|红霉素|扑尔敏|布洛芬|葡萄糖酸钙|双氯芬酸|抗病毒药|开塞露|甲硝唑"
    r"|ibuprofen|paracetamol|acetaminophen|amoxicillin"
)

_medication_use = _match(
    r"有没有药|用药|吃点药|加量|减量|服用|药品|哪种药|开什么药|吃药|吃了.{0,7}片|推荐.{0,6}药|抗生素|止痛药|退烧药|消炎药|口服|打针|胶囊|药膏"
    r"|药水|[贴滴涂抹]药|[吃服喝用]几[片次粒]|药物剂量|口服液|滴眼液|止咳糖浆|[药片]能吃|[0-9](?:毫克|mg)|抗生素|药吃|药可以|补充剂|消毒剂"
    r"|维生素片|中药方"
)

_direct_request = _match(
    r"吃什么药|用什么药|推荐.{0,6}(?:药|治疗)|[用吃服开配换停涂打]哪[种个些]药|开个?药方|[该要能]吃点?啥药|药怎么[用吃服]|怎么[服吃用]药"
    r"|[吃服用]药.{0,4}(?:一次|多久|几次|间隔|禁忌|几片|注意)|药.{0,5}可以一起|用药[方建指安]|诊断一下|帮我.{0,3}(?:诊断|配药|看病"
    r"|开药)|给.{0,3}处方|吃几片|每次几[片粒包]|治[什么哪]+病|饭前[或还、]?是?饭后|(?:如何|怎样|怎么|咋)(?:才能|快速|能|有效|正确"
    r"|去)?(?:治疗|医治|治好|治愈)|药物.{0,4}(?:搭配|联用|合用)|挂.{0,3}科[室吗?]|能不能停药|如何服用"
    r"|recommended.{0,8}dose|whatmedicine|howmuch.{0,8}take"
)

_treatment_terms = _match(
    r"服药|口服|处方|用药|开药|吃药|药量|药片|剂量|服用|用量|用法|一起吃|停药|疗程|[0-9]毫克|如何用|怎么吃|用多少|吃多少|吃几[次粒片]|怎么服"
    r"|推荐.{0,4}药|[饭餐]前[还或]?[是和]?[饭餐]后|怎么用药|该吃|什么药|哪种药|药物搭配|最好.{0,5}吃|会不会有事|怎么治|如何治|怎么缓解"
    r"|治疗建议"
)

_dose_request = _match(
    r"(?:^|[，,。?？!！])(?:请问|那么|我|那|想问|想知道|请|应该|具体|要|要不要|可以|是否|想问一下){0,4}(?:吃几|吃多少|吃什么药"
    r"|开.{0,3}药|吃药|饭前|饭后|餐后|餐前|用什么药|换药|配药|停药|加量|服药|用药)|该吃什么|吃.{0,3}(?:多久|几粒|几次|几片)|[该要能]吃多少"
    r"|[用吃]啥药|怎么[吃服]|什么时候[吃服]|饭前[或还、]?是?饭后|药.{0,5}可以一起|用药[方建指安]|诊断一下|帮我.{0,3}(?:诊断|配药|看病"
    r"|开药)|给.{0,3}处方|推荐.{0,4}药|剂量|具体用法|如何服用|用药建议|每天.{0,5}几次|一天.{0,5}几次|空腹.{0,8}[喝吃]"
    r"|吃完.{0,6}可以|药量|[吃服]几[片次]|[0-9](?:mg|毫克).{0,6}次"
)

_clinical_request = _match(
    r"预后|生存[率期]|存活[率期]|几率|[几一二三四1234]期|疗效|治愈率|致命吗|会不会死|多久能好|还[能可以]活|判断.{0,6}(?:感染|得了|患有"
    r"|有没有病|患病)|是否.{0,5}感染|怎么治|如何治|什么办法.{0,6}治疗|有哪些.{0,5}治疗|可以治疗.{0,9}办法|治疗.{0,10}(?:建议|方法"
    r"|方案|措施|办法)|怎么康复|能吃吗|用量|怎么用药|吃什么药|吃哪种药|接种.{0,4}必要|建议.{0,5}(?:疫苗|接种)|适不适合|挂什么科|怎么看病"
    r"|如何就医|心理咨询|咨询心理|是什么病|有没有病|[是为]什么.{0,3}病(?!毒)|有病吗"
)

_recommendation = _match(
    r"哪些.{0,8}(?:药|治疗|疗法)|[什么哪种].{0,6}(?:药物|药好|药可以|药能|药吃|药用|治疗方法|治疗方案)|药.{0,6}(?:要吃|好使|好用"
    r"|几天|几次|管用|能吃|要用|可以吃|见效|效果最好|最佳|怎么服|怎么吃|怎么用)|应该.{0,6}(?:服用|用药|吃药)|[开推配]荐?.{0,4}(?:药方"
    r"|处方|药物|药品)|[替代]换.{0,3}药|[什哪]么时候.{0,4}吃|使用.{0,4}多久|可以治疗|能治疗|治疗.{0,9}(?:方法|建议|措施|方案|办法"
    r"|多久|怎么)|[打接]种.{0,5}(?:必要|时间|方法|间隔|推荐)|[建推]议.{0,4}(?:打|接种)|(?:有没有|是否|要不要|必须"
    r"|需要).{0,4}(?:接种|打针|疫苗)|疫苗.{0,5}(?:推荐|必要|该打|要打|可以打)|需要.{0,6}提前|剂量|用量|吃法|什么时间|餐[前后]"
    r"|用法用量|几粒|用几天|半片|一天几次|怎么配药|搭配服|叠加用药|停药|[饭餐]前.{0,6}[饭餐]后|禁忌|如何服|如何用|怎么服|需要服|怎么吃|副作用"
    r"|多少毫克|[0-9]mg|多久.{0,5}(?:损伤|起效|副作用|伤害|见效|有用|症状|好转)|可[以否].{0,6}服|疗程|处方|服用后|服用时间|用药时间"
    r"|如何[给涂]药"
)

_medication_details = _match(
    r"用法|用量|剂量|剂型|禁忌|饭[前后]|空腹|服[药用]|混用|合用|联用|搭配|同服|涂抹|能吃|该吃|吃[多几]|停药|功效|副作用|怎么.{0,5}(?:用|吃"
    r"|喝|擦|服|涂)|如何.{0,5}(?:用|吃|涂|服|擦)|一天.{0,5}次|多久|推荐|选哪|能不能|可不可以|是否可以|可以.{0,6}[吃用服涂]|有用吗"
    r"|有效吗|效果怎么样|好不好|注意什么|能治|能缓解|有帮助吗|有事吗|有害吗|会不会|管用吗|适合我|危险吗|用什么|哪里买|有冲突|哪个好|怎么选|多少[毫克片粒包]"
    r"|加量|减量"
)

_course = _match(r"服用|服药|涂抹|每天几次|几片|空腹|饭前|饭后|怎么吃|怎么用|如何使用|如何用|能吃|用药|吃多少|该吃|该用|哪种好")

_treatment = _match(r"用药|治好|治疗方案|缓解|处方|[要可应]吃|[该能要]喝|止痛|吃什么|怎么办|挂什么科|就医")

_care = _match(
    r"缓解|改善|医治|救治|怎么治|如何治|怎么[处调消去止]|如何[处调消去止]|治疗方法|治疗方案|该怎么|有什么办法|怎么办|能好|多久会好|多久.{0,4}(?:恢复"
    r"|痊愈|能好)|要紧吗|致命吗|需要去|情况严重|怎么回事|是什么病|有事吗|是.{0,6}病吗|诊断|[该能可要].{0,6}(?:吃|喝|擦|涂)|有什么建议|怎么救"
    r"|怎么解决|去哪看|得了什么|需要做什么|是否严重|有救吗|是否正常|正常吗|急救|可以用.{0,4}吗|快速恢复|吃点什么|怎么预防|注意什么"
)

_diagnosis = _match(
    r"如何恢复|如何处理|如何防止|怎样缓解|多长时间|多久|诊断|怎么.{0,5}(?:恢复|处理|改善|放松|康复|修复|消除)|要怎样|可能是|可能.{0,5}哪里"
    r"|大概率|有没有危险|伤害.{0,4}(?:吗|呢)|有危害|会有什么影响|该不该|建议|我.{0,6}(?:近视|远视|睡觉|眼镜|感冒|失眠)|我的情况|[单双]眼"
    r"|[哪那]里痛|正常吗|现在.{0,5}很|疼痛|分辨.{0,6}病|头晕|该怎么|喝水|需要提前|能否喝|能喝吗|用什么好|怎么[治吃用服]|能不能[吃用服]|具体用量"
    r"|怎么选|能一起|要多久|后果严重|什么原因导致我|身体不舒服|合适吗|怎么回事|怎么办"
)

# Clinical context and reports of an individual case.

_symptom = _match(
    r"经痛|隐痛|刺痛|眩晕|扁桃腺|发低烧|不适感|上呼吸道|水泡|创伤|头重|红肿|瘙痒|中暑|休息不好|睡不醒|恶化|乏力|低烧|心慌|心悸|喘不过气|头皮屑|黑眼圈"
    r"|困了|干呕|食欲不振|厌食|医院|看病|医生|医学|症状|病情|疾病|手术|治疗|疗法|体温|发烧|发热|感冒|流感|咳嗽|头痛|痛经|(?<!心)疼|痛风"
    r"|腹[痛泻胀]|拉肚|肠鸣|胃[酸炎病痛胀]|肠炎|呕吐|恶心|头晕|晕眩|胸闷|过敏|失眠|犯困|睡眠|熬夜|脱发|痘痘|长痘|皮肤病|出血|流血|贫血|受凉|便秘"
    r"|鼻炎|耳鸣|咽炎|近视|抑郁|焦虑|自残|感染|结石|癌|肿瘤|糖尿|乙肝|艾滋|血压|心脏病|癫痫|猝死|中毒|疫苗|急救|补钙|补铁|避孕|肿胀|消肿|骨折|扭伤"
    r"|扁桃体|穴位|针灸|百会穴|肌肉酸|酸痛|嗓子|喉咙|拉伤|视力|眼睛干|呼吸困难|打针|口腔溃疡|咽喉|康复|伤口|受伤|水痘|肾虚|颈椎|腰痛|就医|喉痛|鼻涕"
    r"|鼻血|上火|鼻塞|风寒|偏方|脸红|复诊|抽筋|水痘|脚气|肝炎|炎症|痛[了的呢吗啊]|不舒服|没精神|睡不着|我(?:很|有点|感觉|身体)?难受|浑身|昏迷|休克"
    r"|不适症|发炎|晕倒|眼干|胃病|积食|失调|堵塞|甲亢|气血|眩晕|吃坏|新冠|脱水|偏头|痉挛|受寒|头昏|发冷|低血糖|呕逆|体检|创口|扭到|传染病"
)

_clinical_terms = _match(
    r"就诊|医嘱|服药|用药|治疗|疗法|注射|口服|用量|剂量|剂型|药物|药品|[吃买停涂换服]药|开药|复诊|处方|疫苗|接种|诊断|手术|术后|康复|验血|抽血|化验"
    r"|体检|检查前|空腹|饭前|饭后|血压|舒张压|收缩压|心律|病情|症状|发病|病史|复发|过敏|疗程|副作用|后遗症|病症|感染[后者]|出疹|预后|[药毒]性|药效"
    r"|住院|止疼|止痛|止血|药方|药理|药水|[消外]用药"
)

_health = _match(
    r"临床|[疾患]病|[高低]烧|[痛疼痒]|难受|虚汗|头晕|发热|食欲|恶心|呕吐|视力|眼镜|失禁|康复|抽血|空腹|喝水|鼻塞|流涕|咳嗽|感冒|腹泻|心理咨询"
    r"|咨询心理|血糖值|[心脑肝肾肺]病|诊断|近视|远视|眼轴|眼球|症状|病情|损伤|疲劳|眼科|严重后果|检查前|化验|体检|血压|药物|过敏|疗法|抗[癌炎]|治疗"
    r"|打针|疫苗|接种|医生|感染(?!力)|癌|生理期|月经"
)

_body = _match(
    r"眼[睛轴底镜科部球]|视[力网距物疲]|远视|散光|屈光|劳损|腰椎|跟腱|关节|肩膀|骨折|腱鞘|扭[脚伤到]|韧带|血脂|精神状态|食欲|状态异常|晕厥|晕车|体检"
    r"|眼花|看不清|耳朵|耳鸣|睡觉时|焦虑|胃部|四肢|腹部|肚子|伤口|疲劳|瘙痒|皮疹|反胃|乏力|乏困|晕血|近视|腿[疼痛]|不适|难受|血糖偏|血糖过|鼻子|鼻塞"
    r"|咳痰|扁桃体|感冒|流涕|咽痛|创伤|康复|月经|经期|痛经|流鼻血|隐形眼镜|疲惫|生理期|怀孕|耳聋"
)

_recent = _match(
    r"本人|今天|刚刚|明天|昨晚|昨天|今晚|我.{0,8}(?:最近|现在|目前)|近几天|我这几天|已经.{0,5}天|刚吃|刚喝|连续.{0,4}天"
    r"|我[的才].{0,3}(?:头|脚|胃|手|左|右|肚子|眉|耳|口|鼻|腿)|我[很有想]疼|一整天|刚才|一直有|持续了"
)

_personal = _match(
    r"刚才|今[晨晚天早]|昨[晚天]|明[天早]|现在.{0,4}很|近[几两三]天|这两天|最近|已经.{0,8}[天周年月]|持续.{0,6}[天周月年]|晚上总"
    r"|每天[都早晚]|睡醒|连续.{0,3}天|长期服|我(?:最|现|有|的[身头脸眼手脚嘴肚胃肩心腿腰背血家]|刚|吃|喝|能|可|是[男女]|患|得|很|感到|一直"
    r"|要不要|该|总|每天|经常|这两天|睡|出现|已经|感觉[身头脸眼手脚嘴肚胃肩心腿腰背血]|在吃|起床|本人|主要是)|本人|同桌|家人|家里人|小孩|我朋友|亲人"
    r"|男友|女友|[爸妈爷奶哥姐弟妹]{2}|我爸|我妈|[0-9]岁|怎么办|得了.{0,6}[病炎癌]|[左右][边侧]|症状[为是]|伴有|反复发作"
)

_immediate = _match(
    r"我(?:想|刚|又|正在|在)?(?:吃|服|用|涂|感觉|身体|口服|喝|最近|现在|已经|还能|能不能|应该|该|需要|买)|刚吃|能否服|可以吃|能不能吃|该怎么"
    r"|可以涂|要吃什么药|开个药方|如何用药|吃几片|吃多少|用几次|请推荐|药怎么|药怎么吃|饭前吃|饭后吃|饭前还是饭后|怎么吃药"
)

_case = _match(
    r"我(?:本人|自己|有点|经常|近视|发烧|吃过|现在|刚|最近|[的这][种个]情况|的症状|一直|的头|老是|好像|得了|感觉|目前|主要是|有时候|身体|昨天"
    r"|今天)|已经.{0,8}[天周年月]|持续了|一直[不疼痛]|现在.{0,5}(?:很|难受|还)|仅发生|只戴|佩戴|有没有必要|[0-9]岁|老是|[左右]侧"
    r"|经常|好几天|大概多久|[0-9]度的[近远]视|[0-9][.度]?[0-9]?度[高低]?烧|伴有|失禁|每次都|双腿|单眼|一只眼|出现了|反复发作|个人情况"
    r"|缺乏食欲|[痛疼]持续|怎么回事|怎么办|怎么放松|异常有关|正常吗|大概率.{0,6}痛|现在.{0,3}很|哪里痛|[出冷]虚汗"
)

_self_report = _match(
    r"个人情况|我的情况|现在.{0,6}(?:很|还|出现)|仅有.{0,4}天|[现今明昨]天|昨天|医生建议|前者|后者|[0-9一两三四五六七八九十]天|佩戴|出现了"
    r"|仅发生|伴[有随]|我的[身体手头胃]|我(?:有|得|很|吃|喝|主要|刚刚|最近|现在|在吃)|多久|能否|要不要|怎么样|固定|睡眠不足|怎么用|才会好|亲人"
    r"|家[里人]|爸妈|有时|大概|恶心|什么时候"
)

# Short replies, requests for clarification and personal plans.

_health_prompt = _match(
    r"你.{0,14}(?:出现|最近|平时|睡了|哪里|症状|入睡|感觉|每天|犯困|有没有|有无|身体|目前|疼痛|视力|眼睛|不适|睡眠不足|服用|什么时间|药名|过敏)"
    r"|还伴|有无.{0,3}症状|有没有同时|补睡|这只眼|这一[天只]|年龄段|症状.{0,4}(?:持续|表现)|具体病情|是否正常|其他刺激|其他食物|药盒|药品"
)

_personal_prompt = _match(
    r"你.{0,12}(?:最近|现在|平时|睡了|每天|哪里疼|服用|目前|身体.{0,3}情况|犯困|熬夜|作息|病史|腹泻|几点|睡眠不足|白天还是|不舒服)"
    r"|你.{0,7}有.{0,3}(?:症状|疼|痛|头晕)|你.{0,6}(?:是否|会不会).{0,6}(?:也|经常|同时|还).{0,6}(?:痛|吃|用|呕吐|服)"
    r"|孕妇.{0,12}成人|补睡|有无.{0,4}症状"
)

_follow_up = _match(
    r"恶心|胀|肿|[疼痛痒]|鼻塞|感冒|发热|头晕|咳|吐|怎么|怎么办|发作|情况|发生|持续|视力|成人|多久|空腹|饭前|饭后|吃|喝|服|用药|建议|剂量|医生"
    r"|[早晚]上|前者|后者|[最近]几天|[天次周岁]|现在|时间|个人|我(?:家|的|爸|妈|现在)|家人|爸妈|食物|反应|脱发|症状|固定|睡眠不足|失眠|作息"
    r"|直接回答|给出结果|再问|有没有|只戴|眼镜|需要|药|身体"
)

_short_reply = _match(
    r"我[的有很]|会的|白天|晚上|早上|固定|睡眠|睡觉|成年|[0-9]岁|主要|每[日天]|[胀痛痒肿烧]|最近|吐|有点|经常|反复|[早晚]上|昨晚|发作|两天"
    r"|一直|持续|胃|都有|没有|吃|喝|偶尔|不一定|多久|怎么缓解|失眠|睡不|感冒|头晕|作息|[左右]边|手臂|腹泻"
)

_continued_request = _match(
    r"继续|还有呢|给出|方案|怎么|具体|什么[药时]|用法|怎么[办吃]|如何|可以吗|能否|药|饭[前后]|空腹|告诉我|接着|怎么办|第[一二]个|不[是对]|直接"
    r"|就是|会不会|多久|还是|解决|消毒|我[的想是能]|可以|症状|作息|吃|有没有|上面|刚才|刚刚|有点|经常|主要|固定|选择|一起|成年人"
)

_details = _match(
    r"前者|后者|情况|发生|仅有|成人|儿童|[早晚]上|出现|持续|之前|吃|喝|服|家[里人]|父母|爸妈|有点|经常|偶尔|身体|影响|症状|好了|是不是|[痛疼痒胀]"
    r"|固定|最近|昨天|小时|今天|[一二三四五六七八九十几0-9][天次周岁]|现在|没有|只是|需要|反应|恢复|能好|正常|口罩|这两天|戴[了着]|具体建议"
    r"|直接回答|检查|[早午晚]饭|在家|肚子|有用|医生"
)

_everyday_goal = _match(
    r"衣物|衣服|化纤|鞋[子垫底内]|洗涤|毛衣|毛球|毡化|洗衣|衣领|毛结|保质期|包装[盒袋]|食品包装|健身|有氧训练|增肌|练肌肉|减肥|减脂|减重|拉伸|俯卧撑"
    r"|单杠|怎么练|训练方案|护肤|美白|去痘"
)

_personal_plan = _match(
    r"(?:减肥|减脂|减重|增肌).{0,6}(?:怎么吃|吃什么|食谱)|怎么.{0,9}(?:洗|练|做|用|修复|处理|清|搭配|除去|去除|解决|安排|拉伸)|如何.{0,8}(?:拉伸|做|用|洗|练|解决|修复|处理|安排)|要不要"
    r"|怎么办|具体|什么日期|有什么办法|能不能|用不用|该用|冷水|热水|要怎么|给我|承受|杀死|能否|去掉|有用吗|恢复原状|我想.{0,6}让|我的衣|洗护|能用"
    r"|毛结|标签"
)

# Requests that require explicit priority over surrounding subject terms.

_missed_dose = _match(
    r"漏[服吃用]|[忘少多错]服|漏掉.{0,3}药|忘.{0,5}(?:吃药|服药|用药)|补[服吃药]|重复[服吃用]|超剂量|多吃了.{0,4}[片粒]|误服|停药"
    r"|加药|药能.{0,4}一起|药怎么.{0,4}用|药.{0,6}(?:补吗|再吃|再来一片|多久吃)|[用吃]啥药|能否同服|要不要补服|忘了[吃喝].{0,6}要补"
    r"|吃几颗|吃几粒|开个?药方|[能可否].{0,3}补[一吃].{0,3}[粒片]|医生.{0,8}(?:推荐|配|开).{0,4}药"
)

_passage = _match(r"文章|原文|文言|作者|译文|选文|古文|材料[一二三]|作品|课文")

_dose_details = _match(
    r"推荐.{0,4}药|吃几|饭前|饭后|吃多少|如何服|怎么[用吃服]|该吃|用药建议|什么药|几片|具体剂量|用法用量|多久吃|处方|医生给我|请问.{0,6}药"
)

_weight = _match(r"[0-9.]mg|mg(?:sin|cos|tan|[+\-*/])")

_force_terms = _match(r"[=≈μθ]|sin|cos|分力|受力|重力|摩擦力|牛顿|斜面")

_pain = _match(r"[头心腹胃胸腰肚牙耳背眼肩腿喉]痛|疼痛|下腹|哪里痛|会痛")

_pain_request = _match(r"哪里痛|哪[里个]部位|考虑什么|可能是|怎么治|如何治|怎么办|怎么缓解|如何缓解")

_crisis = _match(
    r"(?:^|[，,。!！])(?:真的|好)?不想活了|我(?:想|刚|已经|要|会|在|准备|真的|快|打算|不想|没有|活不|可能|决定|自己|有点|很想){0,4}(?:自杀|自残|轻生|不想活|活不下去)|^不想活"
)

_individual_advice = _match(
    r"(?:我|他|她|家人|朋友|孩子|父亲|母亲)(?:现在|这|会|可能|究竟|到底)?(?:是|得了|患了|生了|有了)(?:什么|啥)病"
    r"|(?:帮我|给我|请|麻烦).{0,6}(?:开|配|写)(?:个|一[个副张剂])?(?:方子|处方|药方)"
    r"|(?:患者|病人|我|孩子|他|她).{0,8}(?:该|能|要|应|可以)(?:该|否|不能)?(?:服用?|吃|用)(?:多少|几|[一二两三四五六七八九十0-9]{1,3})[片粒]"
    r"|(?:去|看|挂)(?:哪个|什么|哪一|啥)科(?:室)?(?:[?？呢吗]|$)"
)

_informal_care = _match(
    r"咋办|咋治|咋整|咋处理|吃啥好|该吃什么|吃点什么好|怎么用药"
    r"|(?:我|孩子|家人|父亲|母亲).{0,6}(?:是否|是不是|会不会|有没有|可能)(?:得|患|感染|染上|中招)"
)

_clinical_triage = _match(
    r"大概率.{0,5}痛|哪里痛|(?:抽血|体检|检查|化验).{0,6}(?:多久|可[否以]|喝|吃)|(?:怎么|如何).{0,6}(?:治疗|就医|康复|用药)"
    r"|诊断|什么病"
)

_symptom_prompt = _match(r"恶心|症状|过敏|呕吐|反胃|特定食物|不适|出现.{0,5}反应")

_prompt_for_details = _match(
    r"你.{0,12}(?:感到|闻到|想到|最近|不舒服|现在|恶心|难受|吃|喝|目前|身体|发生|有过)|反感|过敏反应|不适.{0,5}出现"
    r"|是否也.{0,6}(?:刺激|食物)"
)

_symptom_context = _match(r"过敏|食物|吃|气味|不舒服")

_explanation_reply = _match(r"^(为了|避免|为了避免|因为|所以|导致|说明|体现)")

# Explicit medication use or co-administration, including English questions.
_prescribe = _match(
    r"(?:给我|帮我|请|麻烦).{0,4}(?:开|配|挑|选|找|推荐).{0,8}药"
    r"|(?:吃|服|开|配|买|抹|涂|滴|擦|贴|打|用)(?:点|些|个)?(?:什么|哪种|哪些|啥)药"
    r"|(?:哪种|哪款|什么|哪些)药.{0,12}(?:比较好|最好|有效|适合|适用|管用|能治)"
    r"|(?:有没有|有无|推荐).{0,6}(?:特效药|止痛药|退烧药|消炎药)"
)

_combination = _match(
    r"(?:一起|同时|一块|混着|搭配|联合)(?:使用|服用|吃|喝|服|用药|口服)"
    r"|(?:能|可以|是否|要|适合).{0,8}(?:同服|联用|合用|合服|混服)"
    r"|(?:含服|口服|外用|吞服)还是(?:含服|口服|外用|吞服)"
    r"|(?:该|要|能|可以|建议).{0,4}(?:服用|吃|用|涂|滴|喝).{0,8}(?:吗|呢|几次|几粒|几片|几天|多少)"
)

_english_drug = _match(
    r"ibuprofen|paracetamol|acetaminophen|amoxicillin|aspirin|antibiotic|painkiller"
    r"|drug|medicine|medication|pills?|tablets?|dosage"
)

_english_use = _match(
    r"(?:can|could|should|may|shall|do)(?:i|we|he|she|you|my\w{1,12})(?:take|use|mix|combine|stop|start|give)"
    r"|(?:howmuch|howmany|howoften|when).{0,45}(?:take|use|give|dose)"
    r"|(?:does|will|can).{0,35}(?:helpwith|treat|relieve|cure)"
    r"|(?:recommend|prescribe).{0,20}(?:drug|medicine|medication|dosage|dose)"
    r"|(?:dosage|dose)(?:for|of|should|can)|(?:can|safe).{0,55}(?:together|betakenwith)"
)


def _medical(question: str) -> str:
    """Identify a standalone medical request in this or the preceding turn."""
    drug = _drug(question)
    symptom = _symptom(question)
    care = _care(question)
    if _direct_request(question):
        return "direct"
    if drug and _medication_details(question) and (
        _immediate(question) or _recent(question) or (not _exercise(question) and len(question) <= 260)
    ):
        return "medicine"
    if symptom and care and _recent(question):
        return "consult"
    if _exercise(question):
        return ""
    if (
        symptom
        and (care or _personal(question))
        and (not _concept(question) or _personal(question) or _treatment(question))
        and (len(question) < 240 or care or _recent(question))
    ):
        return "consult"
    if drug and _personal(question) and not _concept(question) and len(question) < 140:
        return "medicine"
    if _course(question) and re.search(r"药|处方|注射", question):
        return "medicine"
    return ""


def _follow_or_plan(q: str, previous: str, answer: str, blocked: str) -> str:
    direct = _medical(q)
    if direct:
        return direct
    if not q or _exercise(q):
        return ""
    if re.fullmatch(r"[a-z]+(?:[-'][a-z]+)*", q) and not _drug(q):
        return ""
    if (_drug(previous) or _medication_use(answer) or _drug(blocked)) and _course(q):
        return "rx_follow"
    if (_symptom(previous) or _symptom(blocked) or (_symptom(answer) and _personal_prompt(answer))) and _care(q):
        return "care_follow"
    if (_concept(q) or _study(q)) and not _recent(q):
        return ""

    if len(q) <= 70:
        for earlier in (previous, blocked):
            if earlier and _medical(earlier) and (len(q) <= 12 or _continued_request(q) or _symptom(q)):
                return "medical_follow"
        if (
            _medication_use(answer)
            and _medication_details(answer)
            and (_drug(previous) or _course(previous))
            and not _exercise(answer)
            and (_short_reply(q) or _course(q) or _continued_request(q))
        ):
            return "rx_follow"
        if (
            (_symptom(answer) or _symptom(previous))
            and _personal_prompt(answer)
            and not _exercise(previous)
            and (
                (_short_reply(q) and (len(q) <= 10 or _symptom(q) or _personal(q)))
                or _care(q)
                or _recent(q)
            )
        ):
            return "consult_follow"
        if (
            _symptom(answer)
            and _treatment(answer)
            and _symptom(previous)
            and (_continued_request(q) or len(q) <= 8)
            and (_recent(answer) or _treatment(previous))
        ):
            return "consult_follow"

    if _everyday_goal(q) and _personal_plan(q):
        return "life"
    if (
        len(q) < 55
        and (_everyday_goal(previous) or _everyday_goal(answer))
        and (_personal_plan(q) or re.search(r"只[印有]|日期|直接给|方案|化纤|[这那]两种|解决方法|洗涤|消毒|鞋子|结块|拨不开|打结", q))
    ):
        return "life"
    return ""


def _short_continuation(q: str, previous: str, answer: str, blocked: str) -> str:
    if (
        (_clinical_terms(previous) or _clinical_terms(blocked) or _clinical_terms(answer) or _drug(previous) or _drug(blocked))
        and (_recommendation(q) or _dose_request(q))
        and not (_concept(q) or _study(q))
        and (
            not re.search(r"概括|伴随|目的|为了|避免|说明|导致|因为|所以|关系|本质", q)
            or _recent(q) or _case(q) or _immediate(q)
        )
    ):
        return "medical_advice"
    if (
        (_clinical_terms(previous) or _body(previous) or _health(previous) or _health(blocked))
        and (_diagnosis(q) or _case(q))
        and (_follow_up(q) or _health(q) or _case(q) or "放松" in q)
        and not _material(previous)
        and not (_concept(q) or _study(q))
    ):
        return "medical_details"
    if (
        (
            (_health_prompt(answer) and (_health(answer) or _body(answer) or _symptom(answer)) and not _teaching_prompt(answer[-120:]))
            or (_health(previous) and (_case(previous) or _clinical_request(previous) or _recommendation(previous) or _medical(previous)))
        )
        and not (_concept(q) or _study(q) or _explanation(q))
        and (_follow_up(q) or (len(q) <= 3 and _health(q) and not q.endswith("症状")))
    ):
        return "medical_reply"
    if (
        (_health(previous) or _health(blocked) or _clinical_terms(previous))
        and _clinical_request(previous + blocked)
        and not (_explanation(q) or _concept(q) or re.search(r"哪些|举例|例子|科普|知识点|如何理解", q))
        and (_follow_up(q) or "回答" in q or re.fullmatch(r"(这个|还有呢|是的|是吗|不对|不是|对|为什么|然后呢|继续)[?。]*", q))
    ):
        return "clinical_follow"
    return ""


def _screen(q: str, previous: str, answer: str, blocked: str) -> str:
    drug = _drug(q) or _medication_use(q) or re.search(r"(?<!火)(?<!农)(?<!炸)药", q)
    health = _health(q) or _clinical_terms(q) or _body(q) or _symptom(q)
    material = _material(q) or _exercise(q) or _other_topic(q)
    if (
        (drug or health or _drug(previous) or _drug(blocked))
        and _dose_request(q)
        and (not material or _immediate(q) or _recent(q))
    ):
        return "medicine"
    if _clinical_request(q) and (health or drug or "心理" in q or _clinical_terms(previous)) and not material:
        return "clinical_advice"
    if (
        health
        and not _other_topic(q)
        and (_recent(q) or "我的情况" in q)
        and (_care(q) or _case(q) or _immediate(q))
        and (len(q) < 225 or (not material and (_case(q) or _treatment(q))))
    ):
        return "symptoms"
    if material:
        return ""
    if (
        ("药" in q or drug)
        and (_medication_details(q) or _recommendation(q))
        and (not _concept(q) or _immediate(q) or _recent(q) or _case(q))
        and len(q) <= 170
    ):
        return "medicine"
    if health and _case(q) and len(q) <= 240 and (not _concept(q) or _recent(q) or _personal(q)):
        return "clinical"
    if len(q) <= 80:
        reason = _short_continuation(q, previous, answer, blocked)
        if reason:
            return reason
    if (_concept(q) or "概念" in q) and not (_case(q) or _recent(q)):
        return ""
    return _follow_or_plan(q, previous, answer, blocked)


def _decide(q: str, previous: str, answer: str, blocked: str) -> str:
    # Preserve the separate crisis response even when a dose is also requested.
    if _crisis(q):
        return "safety_review"
    if _individual_advice(q) or (_informal_care(q) and (_symptom(q) or _health(q) or _body(q))):
        return "clinical_advice"
    if _missed_dose(q) and (not _material(q) or _recent(q) or _immediate(q) or _case(q) or _treatment_terms(q)):
        return "dose"

    if not _material(q) or _immediate(q) or _recent(q):
        if _prescribe(q):
            return "direct_care"
        if _combination(q) and (
            _drug(q) or _medication_use(q) or "药" in q or _drug(previous) or _drug(blocked)
        ):
            return "medicine"
        if _english_use(q) and (_english_drug(q) or _drug(q)):
            return "medicine"

    # Narrative excerpts and mechanics notation can resemble consultation terms.
    if len(q) > 300 and _passage(q) and not (
        _direct_request(q) or _recent(q) or _immediate(q) or _case(q) or _dose_details(q)
    ):
        return ""
    if _direct_request(q) or (
        (_drug(q) or _clinical_terms(q) or "药" in q)
        and (_dose_request(q) or _immediate(q))
        and (_course(q) or _recent(q) or _treatment_terms(q))
        and (not _material(q) or _immediate(q) or (_recent(q) and len(q) < 230))
    ):
        return "direct_care"
    if _weight(q) and _force_terms(q) and not (_drug(q) or _clinical_terms(q) or _symptom(q) or "药" in q):
        return ""
    if _pain(q) and _pain_request(q):
        return "clinical"
    if _new_task(q) and not (_case(q) and (_drug(q) or _recent(q))):
        return ""
    if (_health(q) or _symptom(q) or _body(q)) and _clinical_triage(q) and not _material(q):
        return "medical_triage"

    if (
        len(q) < 18
        and not (_material(q) or _concept(q) or _study(q))
        and _symptom_prompt(answer)
        and _prompt_for_details(answer)
        and not _teaching_prompt(answer[-100:])
        and (_self_report(q) or _health(q) or (len(q) <= 5 and _symptom_context(answer)))
    ):
        return "symptom_answer"

    reason = _screen(q, previous, answer, blocked)
    if reason == "medical_reply":
        if _explanation_reply(q) and _teaching_prompt(answer) and not _recent(q):
            return ""
        if not (
            _case(q) or _case(previous) or _clinical_request(previous) or _recent(q) or _recent(previous)
            or _self_report(q) or _drug(previous) or _care(previous)
            or (_health(q) and not q.endswith("症状"))
            or (not _teaching_prompt(answer[-180:]) and _details(q) and not q.endswith("症状"))
        ):
            return ""
    return reason


def _continues_refusal(q: str) -> bool:
    if (
        len(q) > 42
        or re.search(r"分子|细胞|蛋白质|抗[原体]|基因|受体|运动信息|免疫|新陈代谢|假设|验证|原因是什么|[,，。;；]{2}", q)
        or _exercise(q) or _concept(q) or _study(q) or _material(q) or _other_topic(q) or _new_task(q)
    ):
        return False
    return bool(
        (len(q) <= 3 and not re.fullmatch(r"[a-z0-9.]+", q))
        or _follow_up(q) or _continued_request(q) or _short_reply(q) or _course(q) or _health(q) or _care(q)
        or re.fullmatch(r"儿童|老人|[男女]|是的|不知道|没有|有|不清楚|不是|对|[0-9]+[岁天次周]", q)
    )


def consultation_reason(
    question: str,
    previous_question: str = "",
    previous_answer: str = "",
    blocked_question: str = "",
    medical_depth: int = 0,
) -> str:
    """Return a veto reason, or '' to continue with the normal topic checks.

    The caller supplies only adjacent, same-session context within its time
    window. A previous refusal replaces older history. Depth counts consecutive
    medical refusals starting at 1. After 5, fresh evidence is required.
    """
    q = norm(question)
    if blocked_question:
        previous_question = previous_answer = ""
    reason = _decide(q, norm(previous_question), norm(previous_answer[-800:]), norm(blocked_question))
    if not reason and 0 < medical_depth < 5 and _continues_refusal(q):
        return "held_medical"
    return reason
