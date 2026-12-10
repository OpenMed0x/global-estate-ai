"""内置示例数据：全球优质地段的标准化指标与知识文档。

注意：所有数值均为用于演示的示意数据，不代表实时行情，不构成投资建议。
真实接入请实现 sources.BaseDataSource 并替换 DATA_SOURCE 配置。
"""
from __future__ import annotations

METRIC_DEFINITIONS: dict[str, dict] = {
    "price_to_rent": {"label": "租售比（房价/年租金）", "good": "low", "unit": "倍", "desc": "数值越低，租金回报相对房价越高。"},
    "gross_yield": {"label": "毛租金回报率", "good": "high", "unit": "%", "desc": "年租金除以房价，衡量持有期现金流。"},
    "price_to_income": {"label": "房价收入比", "good": "low", "unit": "倍", "desc": "家庭年收入购买一套住房所需倍数，衡量可负担性。"},
    "vacancy": {"label": "空置率", "good": "low", "unit": "%", "desc": "空置率越低，租赁需求越扎实。"},
    "pop_growth": {"label": "三年人口增速", "good": "high", "unit": "%", "desc": "常住人口增长带来住房与租赁需求。"},
    "infra": {"label": "基础设施与通勤", "good": "high", "unit": "分", "desc": "轨交密度、通勤时长、医疗与商业配套的 0-10 评分。"},
    "school": {"label": "教育资源", "good": "high", "unit": "分", "desc": "学区质量与教育配套的 0-10 评分。"},
    "safety": {"label": "安全与治安", "good": "high", "unit": "分", "desc": "犯罪率与居住安全感的 0-10 评分。"},
    "liquidity": {"label": "流动性", "good": "high", "unit": "分", "desc": "成交周期、买卖活跃度与挂牌去化速度的 0-10 评分。"},
    "affordability": {"label": "可负担性", "good": "high", "unit": "分", "desc": "结合收入、首付门槛与信贷环境的 0-10 评分。"},
    "regulatory_risk": {"label": "政策与监管风险", "good": "low", "unit": "分", "desc": "限购、限租、税费与外资准入的不确定性，0-10 分越高风险越大。"},
    "climate": {"label": "气候韧性", "good": "high", "unit": "分", "desc": "应对高温、洪涝、海平面上升等风险的 0-10 评分。"},
}

LOCATIONS: list[dict] = [
    {
        "id": "sh-lujiazui", "city": "上海", "country": "中国", "region": "浦东新区",
        "neighborhood": "陆家嘴", "aliases": ["上海", "陆家嘴", "浦东", "shanghai", "lujiazui"],
        "geo": {"lat": 31.2397, "lng": 121.5039, "crs": "gcj02"},
        "summary": "金融业核心区，甲级写字楼与高端住宅密集，轨交与商业配套极强；单价高、租售比偏低，政策敏感度中等。",
        "metrics": {"price_to_rent": 52, "gross_yield": 1.9, "price_to_income": 29, "vacancy": 6.1, "pop_growth": 1.6, "infra": 9.7, "school": 8.8, "safety": 9.2, "liquidity": 8.6, "affordability": 2.8, "regulatory_risk": 5.6, "climate": 6.8},
    },
    {
        "id": "sz-nanshan", "city": "深圳", "country": "中国", "region": "南山区",
        "neighborhood": "科技园/后海", "aliases": ["深圳", "南山", "科技园", "后海", "shenzhen", "nanshan"],
        "geo": {"lat": 22.5175, "lng": 113.9304, "crs": "gcj02"},
        "summary": "科技产业与高收入就业集聚，住房稀缺性强、人口持续流入；房价收入比极高，现金流回报弱。",
        "metrics": {"price_to_rent": 49, "gross_yield": 2.0, "price_to_income": 31, "vacancy": 4.8, "pop_growth": 2.4, "infra": 9.2, "school": 8.3, "safety": 9.0, "liquidity": 8.4, "affordability": 2.4, "regulatory_risk": 5.2, "climate": 7.0},
    },
    {
        "id": "bj-haidian", "city": "北京", "country": "中国", "region": "海淀区",
        "neighborhood": "中关村/海淀学区", "aliases": ["北京", "海淀", "中关村", "学区", "beijing", "haidian"],
        "geo": {"lat": 39.9836, "lng": 116.3164, "crs": "gcj02"},
        "summary": "顶级教育与科研资源集聚，学区溢价显著；政策与交易限制较强，流动性受调控影响明显。",
        "metrics": {"price_to_rent": 55, "gross_yield": 1.8, "price_to_income": 32, "vacancy": 5.4, "pop_growth": 0.8, "infra": 9.3, "school": 9.8, "safety": 9.3, "liquidity": 7.4, "affordability": 2.2, "regulatory_risk": 6.8, "climate": 6.5},
    },
    {
        "id": "nyc-ues", "city": "纽约", "country": "美国", "region": "曼哈顿",
        "neighborhood": "上东城", "aliases": ["纽约", "曼哈顿", "上东城", "new york", "manhattan", "ues"],
        "geo": {"lat": 40.7736, "lng": -73.9566, "crs": "wgs84"},
        "summary": "全球金融与文化中心的核心居住区，流动性极佳、租赁市场深；税费与持有成本高，价格门槛极高。",
        "metrics": {"price_to_rent": 34, "gross_yield": 2.9, "price_to_income": 13, "vacancy": 5.8, "pop_growth": 0.6, "infra": 9.8, "school": 9.1, "safety": 8.2, "liquidity": 9.6, "affordability": 4.0, "regulatory_risk": 4.2, "climate": 6.9},
    },
    {
        "id": "sf-palo-alto", "city": "帕洛阿尔托", "country": "美国", "region": "旧金山湾区",
        "neighborhood": "Palo Alto", "aliases": ["旧金山", "湾区", "帕洛阿尔托", "palo alto", "san francisco", "silicon valley"],
        "geo": {"lat": 37.4419, "lng": -122.143, "crs": "wgs84"},
        "summary": "硅谷就业与教育资源密集，长期需求强劲；房价收入比极高，灾害与保险成本是重要风险项。",
        "metrics": {"price_to_rent": 46, "gross_yield": 2.2, "price_to_income": 19, "vacancy": 3.9, "pop_growth": 1.1, "infra": 8.4, "school": 9.7, "safety": 8.5, "liquidity": 8.0, "affordability": 3.2, "regulatory_risk": 5.8, "climate": 5.4},
    },
    {
        "id": "ldn-kensington", "city": "伦敦", "country": "英国", "region": "肯辛顿-切尔西",
        "neighborhood": "Kensington", "aliases": ["伦敦", "肯辛顿", "kensington", "london"],
        "geo": {"lat": 51.4991, "lng": -0.1938, "crs": "wgs84"},
        "summary": "老牌全球财富聚居区，教育资源与国际流动性突出；印花税与持有成本较高，租售比一般。",
        "metrics": {"price_to_rent": 41, "gross_yield": 2.4, "price_to_income": 17, "vacancy": 5.1, "pop_growth": 0.7, "infra": 9.5, "school": 9.3, "safety": 8.6, "liquidity": 8.8, "affordability": 3.6, "regulatory_risk": 5.4, "climate": 7.2},
    },
    {
        "id": "tky-minato", "city": "东京", "country": "日本", "region": "港区",
        "neighborhood": "麻布/六本木", "aliases": ["东京", "港区", "麻布", "六本木", "tokyo", "minato", "azabu"],
        "geo": {"lat": 35.6586, "lng": 139.7454, "crs": "wgs84"},
        "summary": "使馆区与高端住宅聚集，租售比相对友好、人口与资本持续流入；地震韧性与建筑老化需重点核查。",
        "metrics": {"price_to_rent": 28, "gross_yield": 3.6, "price_to_income": 12, "vacancy": 4.2, "pop_growth": 1.4, "infra": 9.6, "school": 8.6, "safety": 9.5, "liquidity": 8.9, "affordability": 5.6, "regulatory_risk": 3.2, "climate": 5.8},
    },
    {
        "id": "sg-orchard", "city": "新加坡", "country": "新加坡", "region": "乌节/滨海湾",
        "neighborhood": "Orchard - Marina Bay", "aliases": ["新加坡", "乌节", "滨海湾", "singapore", "orchard", "marina bay"],
        "geo": {"lat": 1.3048, "lng": 103.8318, "crs": "wgs84"},
        "summary": "城市国家核心地段，法治与规划稳定、租赁需求国际化；购房限制与额外买方印花税对外国买家影响显著。",
        "metrics": {"price_to_rent": 37, "gross_yield": 2.7, "price_to_income": 18, "vacancy": 4.5, "pop_growth": 1.2, "infra": 9.7, "school": 9.2, "safety": 9.7, "liquidity": 8.2, "affordability": 3.8, "regulatory_risk": 6.4, "climate": 6.2},
    },
    {
        "id": "syd-eastern", "city": "悉尼", "country": "澳大利亚", "region": "东区",
        "neighborhood": "Bellevue Hill", "aliases": ["悉尼", "东区", "bellevue hill", "sydney"],
        "geo": {"lat": -33.883, "lng": 151.251, "crs": "wgs84"},
        "summary": "传统高净值聚居区，海景与学校资源稀缺；利率敏感度与外语买家监管是主要变量。",
        "metrics": {"price_to_rent": 39, "gross_yield": 2.6, "price_to_income": 16, "vacancy": 3.6, "pop_growth": 1.5, "infra": 8.9, "school": 9.4, "safety": 9.0, "liquidity": 8.1, "affordability": 3.9, "regulatory_risk": 5.6, "climate": 6.4},
    },
    {
        "id": "van-west", "city": "温哥华", "country": "加拿大", "region": "西温哥华",
        "neighborhood": "West Vancouver", "aliases": ["温哥华", "西温", "vancouver", "west vancouver"],
        "geo": {"lat": 49.328, "lng": -123.159, "crs": "wgs84"},
        "summary": "山海资源与学区驱动的高端住宅市场，供应受限；外资税与贷款规则变化影响较大。",
        "metrics": {"price_to_rent": 42, "gross_yield": 2.4, "price_to_income": 15, "vacancy": 3.4, "pop_growth": 1.7, "infra": 8.2, "school": 9.3, "safety": 9.2, "liquidity": 7.6, "affordability": 3.4, "regulatory_risk": 5.9, "climate": 7.8},
    },
    {
        "id": "mun-schwabing", "city": "慕尼黑", "country": "德国", "region": "施瓦宾",
        "neighborhood": "Schwabing", "aliases": ["慕尼黑", "施瓦宾", "munich", "münchen", "schwabing"],
        "geo": {"lat": 48.161, "lng": 11.586, "crs": "wgs84"},
        "summary": "欧洲高收入城市的核心生活区，租售比在城市中相对健康、空置率低；德语区租赁监管较强。",
        "metrics": {"price_to_rent": 30, "gross_yield": 3.3, "price_to_income": 13, "vacancy": 2.8, "pop_growth": 1.0, "infra": 9.1, "school": 8.7, "safety": 9.1, "liquidity": 7.8, "affordability": 5.2, "regulatory_risk": 5.0, "climate": 7.6},
    },
    {
        "id": "dxb-palm", "city": "迪拜", "country": "阿联酋", "region": "棕榈岛",
        "neighborhood": "Palm Jumeirah", "aliases": ["迪拜", "棕榈岛", "dubai", "palm jumeirah"],
        "geo": {"lat": 25.1124, "lng": 55.139, "crs": "wgs84"},
        "summary": "免税与国际化程度高的高端海景市场，租金回报较有竞争力；供应周期与夏季高温是主要风险。",
        "metrics": {"price_to_rent": 24, "gross_yield": 4.2, "price_to_income": 10, "vacancy": 7.2, "pop_growth": 3.1, "infra": 8.8, "school": 8.2, "safety": 8.9, "liquidity": 7.2, "affordability": 6.4, "regulatory_risk": 3.8, "climate": 4.6},
    },
]

KNOWLEDGE_DOCS: list[dict] = [
    {
        "title": "全球不动产投资指标手册",
        "source": "内部方法文档 v1",
        "content": (
            "租售比（房价/年租金）衡量房价相对租金的膨胀程度，数值越低说明租金覆盖价格的能力越强。"
            "毛租金回报率是年租金除以房价，直接反映持有期现金流，但需扣除管理费、空置、税费与维修后才能得到净回报。"
            "房价收入比反映普通家庭购买一套住房需要的年收入倍数，高于 20 通常意味着可负担性压力和更高的政策敏感性。"
            "空置率低于 5% 通常说明租赁需求扎实；高于 8% 需要警惕供应过剩。"
            "三年人口增速体现需求端动能，优质地段往往同时具备就业增长与人口净流入。"
            "基础设施与通勤评分关注轨交密度、到核心就业区的通勤时间、医疗与商业配套。"
            "教育资源评分关注学区稳定性与入学政策，学区溢价在不同国家的制度化程度差异很大。"
            "安全与治安评分影响租金稳定性与长期价值保持。"
            "流动性评分关注成交周期、挂牌去化速度与买卖盘深度，流动性差的资产在下行周期中更难退出。"
            "可负担性评分结合当地收入、首付门槛与信贷环境，决定目标客群广度。"
            "政策与监管风险评分关注限购、限租、税费、外资准入与汇率管制，分数越高不确定性越大。"
            "气候韧性评分关注高温、洪涝、海平面上升、地震与保险成本，是长期持有的隐性成本。"
            "以上指标必须组合解读：高增长地区常伴随低现金流回报，高回报地区常伴随更高政策或气候风险。"
        ),
    },
    {
        "title": "优质地段识别方法论",
        "source": "内部方法文档 v1",
        "content": (
            "优质地段的核心不是单一学区或海景，而是稀缺性、需求广度与退出通道三者的交集。"
            "第一层是就业：附近是否有高生产率产业集群，能否持续吸引高收入租户与买家。"
            "第二层是通勤：到主要就业中心 30 分钟内的轨交覆盖显著提升流动性，并扩大租客池。"
            "第三层是教育：稳定且制度化的教育资源会带来跨周期溢价，但需核查入学政策是否绑定产权或户籍。"
            "第四层是供应约束：历史保护区、限高、土地稀缺与成熟社区会限制新增供应，支撑长期价格。"
            "第五层是治理与风险：地方财政、治安、气候适应能力和建筑维护标准决定隐性持有成本。"
            "对普通人而言，优先选择租客池广、空置率低、流动性好的地段，而不是只追逐价格上涨预期。"
            "现金流为正或接近正的资产，能在利率上行周期中显著降低被迫出售的概率。"
            "跨国投资还需考虑汇率、税务居民身份、跨境持有成本与遗产继承规则。"
        ),
    },
    {
        "title": "风险提示与合规边界",
        "source": "合规说明",
        "content": (
            "本产品提供的所有指标与评分均为研究和教育用途的示意数据，不构成任何投资建议、要约或承诺。"
            "示例数据不代表实时行情，实际决策前必须以官方统计、当地房产登记机构和专业顾问的尽调结果为准。"
            "房地产投资存在价格波动、流动性不足、利率变化、政策调整、汇率与自然灾害等风险。"
            "任何评分模型都是对复杂现实的简化，权重设置反映特定方法论假设，不应被视为唯一决策依据。"
            "自用需求与投资需求的约束条件不同：自住应优先通勤、教育与生活便利；投资应优先现金流与退出能力。"
            "跨境购房需遵守当地关于外资购房、反洗钱、税务申报与资金出境的法律法规。"
        ),
    },
    {
        "title": "区域快照与对比要点",
        "source": "示例数据汇编",
        "content": (
            "上海陆家嘴与深圳南山科技园代表高就业密度、高单价、低现金流回报的核心商务区，适合关注保值与流动性。"
            "北京海淀中关村的教育资源评分极高，但政策敏感度高、流动性受调控影响。"
            "纽约上东城与伦敦肯辛顿具备全球买家基础和深厚租赁市场，但税费与持有成本高。"
            "东京港区在主要城市中租售比相对友好、治安评分高，但建筑老化与抗震需专项核查。"
            "新加坡乌节—滨海湾治理稳定、治安极佳，但额外买方印花税显著影响外国买家成本。"
            "帕洛阿尔托与悉尼东区依赖高收入就业与教育资源，需分别关注灾害保险与利率敏感度。"
            "慕尼黑施瓦宾空置率低、回报相对均衡，但德语区租赁监管较强。"
            "迪拜棕榈岛租金回报较高、人口增长快，但空置率与新增供应波动明显，夏季气候风险突出。"
            "对比时应先看现金流与空置率，再看需求动能，最后看通勤、教育与气候韧性。"
        ),
    },
    {
        "title": "产品使用与数据接入说明",
        "source": "产品文档",
        "content": (
            "用户可以通过自然语言提问，例如：比较东京港区和上海陆家嘴哪个更适合长期持有？"
            "系统会自动识别地段名称，调用指标查询与评分工具，检索知识库并生成带来源标注的回答。"
            "短期对话保存在会话缓冲中，长期偏好与事实写入记忆库，后续提问会自动召回相关记忆。"
            "RSL 递归自进化层会评估每次回答的质量，在检测到引用缺失、免责声明缺失或依据不足时，"
            "提出对提示词、检索数量或评分权重的候选修改，经过小样本验证后决定是否晋升新版本，并保留完整审计日志。"
            "RSL 只调整规则、提示与检索策略，不修改大模型本身的参数。"
            "真实数据源接入需实现 BaseDataSource 接口，提供 list_locations 与 get_location 方法，"
            "并在配置中切换 DATA_SOURCE。字段需映射到统一指标字典，缺失值以 None 表示并跳过归一化。"
        ),
    },
]
