# silverpalace-auto/market.py @ cb9afc49b2a3a82a46810cbf821d21b014a68244
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Shop allowlist. Never buy seals or click an unrecognised offer."""
import re
from .strategy import names
WEIGHTS={'弃子之冠':11,'二进之冠':13,'双射之冠':16,'同盟':12,'苦修':13,'节俭':14,'加冕':13,'饱和集':10,'穷途之冠':12,
'辐射':9,'同谋':10,'上流阶层':9,'孪生之冠':11,'双子之冠':8,'最后一战':10,
'安可':7,'亲与爱':9,'顺与从':8,'跳跃':7,'偶数至上':6,'奇数至上':6,'储君之冠':8,
'特权':9,'首秀':7,'默契之冠':8,'血亲之冠':7,'偶合之冠':7,'金月之冠':7,'霜雪之冠':7,'长风之冠':7,'血蔷之冠':7}
LAGER={'孤独拉格':('散证',10,2),'完美拉格':('族中秘闻',40,5),'四彩拉格':('四家族',40,4),
'琥珀拉格':('成对',15,2),'双料拉格':('双发',20,2),'同心拉格':('同族',15,3),
'五月拉格':('连环',30,3),'三花拉格':('三方',20,2),'烟熏拉格':('三二互证',25,3)}

def affordable(w,cost,money,rec,count=True,*,last=False):
    """Buy rule shared by pilot.shop and the simulator. cost 99 = price unread."""
    if cost>money or not 1<=cost<=18:return False
    if not last and money-cost<5 and w<10:return False  # keep a small reserve except for strong cards
    return not (rec and not count)  # a knower only when the 知情者 x/y count is on screen


def rate(st, n, desc):
    """Rate one offer after ok-sp has verified its name, slot and price."""
    weights = WEIGHTS
    held = names(st)
    slots = st['slots'] - len(st['knowers'])
    rnd = int((st.get('cur_round') or '1/1').split('/')[0])
    if n in LAGER:
        hand,blue,red=LAGER[n]
        if '提升' not in desc or hand not in desc:return None
        # A permanent upgrade consumes no knower slot. Prioritize actual usage.
        uses=st.get('played',{}).get(hand,0)
        w=8 if hand in ('散证','成对','双发') else 6
        w+=min(5,2*uses)
        if hand=='散证' and held & {'加冕','上流阶层','首秀'}:w+=2
        if hand=='成对' and '二进之冠' in held:w+=4
        if hand in ('成对','双发') and held&{'双射之冠','孪生之冠','双子之冠','默契之冠'}:w+=4
        if hand=='同族' and held&{'同盟','亲与爱','血亲之冠'}:w+=6
        if hand=='连环' and held&{'跳跃','顺与从'}:w+=5
        rec=None
    elif n in weights and n not in held and slots>0 and not (st.get('no_face') and n in ('加冕','上流阶层','首秀','安可')):  # these need J/Q/K in the deck
        if n in ('二进之冠','弃子之冠') and '辐射' in held:return None
        if n=='弃子之冠' and '每有1张不计分的传闻+20传闻' not in desc:return None
        w=weights[n]
        rec=dict(id={'穷途之冠':'qiongtu','同盟':'alliance','辐射':'radiate','苦修':'kuxiu'}.get(n,'named'),name=n)
        if re.search('恐惧[：:]',desc):rec['blue']=50;w+=5
        if re.search('狡猾[：:]',desc):rec['red']=10;w+=3
        if re.search('[愉怵]悦[：:]',desc):rec['joy']=1.5;w+=6
        if '加冕' in held and n=='安可':w+=9
        if n=='苦修' and rnd>8:w-=6
        if n=='安可' and '上流阶层' in held:w+=5
        if n=='亲与爱' and '同盟' in held:w+=5
        if n in ('特权','跳跃','首秀','同盟','金月之冠','长风之冠','血蔷之冠','霜雪之冠','偶合之冠') and '双射之冠' in held:w-=3
        if slots<=2 and w<11:w-=4
        if '宿命' in desc and w<10:w-=3
    else:return None
    return w, rec


def select_lagers(st, rows):
    """Prefer upgrades to the two most frequently played hand types."""
    played = st.get('played', {})
    top = sorted(played, key=played.get, reverse=True)[:2]
    main = {name for name in top if played[name] >= 2}
    if len(main) < 2:
        main.update(('成对', '双发'))
    return [row for row in rows if row[1] not in LAGER or LAGER[row[1]][0] in main]


# silverpalace-auto/market.py @ 4adeadae3c4447825361ec185c0d352c5e1f01ca
def sale_status(card):
    """Per instance only. None means no positive evidence of a sale."""
    desc = re.sub(r'\s+', '', card.get('desc') or '')
    if card.get('fated') or re.search(
            r'宿命|(?:无|不|禁).{0,3}(?:卖出|出售)|(?:卖出|出售)或', desc):
        return False
    value = card.get('sellable')
    return value if type(value) is bool else None
