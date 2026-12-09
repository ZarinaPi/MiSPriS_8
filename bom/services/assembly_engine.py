# разрешение аргументов по позициям, проверка и раскрытие состава
import json
from decimal import Decimal, InvalidOperation
from collections import Counter
from copy import deepcopy
from ..database import db
from ..models.product import Product
from ..models.bom_position import BOMPosition
from ..models.assembly import ComponentCard, AssemblySlot, AssemblyRule, AssemblySnapshot
from ..models.order_configuration import ProductConfigurationRole, TemplateParameter
from .classifier_client import request_classifier
from .configuration_engine import validate_expression, infer_expression_type, evaluate, _python_type


def get(model, key):
    row = db.session.get(model, key)
    if row is None: raise LookupError(f'{model.__name__}: {key} не найден')
    return row


def number(v):
    if isinstance(v,bool): raise ValueError('Ожидается число')
    try: n=Decimal(str(v))
    except (InvalidOperation,ValueError,TypeError): raise ValueError('Ожидается число')
    if not n.is_finite(): raise ValueError('Число должно быть конечным')
    return n


def schema(cid, cache):
    if cid is None: raise ValueError('Не назначен класс Classifier')
    if cid not in cache: cache[cid]=request_classifier('GET',f'/api/lr4/classes/{cid}/schema')
    return cache[cid]


def descriptors(cid,cache):
    return {p['code']:p for p in schema(cid,cache)['parameters']}


def validate_values(values, params, partial=False):
    if not isinstance(values,dict): raise ValueError('Характеристики должны быть объектом')
    if set(values)-set(params): raise ValueError(f'Неизвестные параметры: {sorted(set(values)-set(params))}')
    for code,p in params.items():
        if code not in values:
            if p['is_required'] and not partial: raise ValueError(f'Не заполнен {code}')
            continue
        v=values[code]; t=p['value_type']
        if t in ('numeric','integer'):
            if type(v) not in (int,float) or (t=='integer' and type(v) is not int): raise ValueError(f'{code}: неправильный числовой тип')
            n=number(v)
            if (p['min_value'] is not None and n<number(p['min_value'])) or (p['max_value'] is not None and n>number(p['max_value'])): raise ValueError(f'{code}: вне диапазона {p["min_value"]}..{p["max_value"]}')
        elif t=='boolean':
            if type(v) is not bool: raise ValueError(f'{code}: ожидается boolean')
        elif t=='enum':
            if type(v) is not str or v not in (p['allowed_values'] or []): raise ValueError(f'{code}: значение вне перечисления')
        elif t=='enum_set':
            if not isinstance(v,list) or not v or any(type(x) is not str or x not in (p['allowed_values'] or []) for x in v) or len(set(v))!=len(v): raise ValueError(f'{code}: ожидается непустой список уникальных допустимых значений')
        elif t=='string':
            if type(v) is not str: raise ValueError(f'{code}: ожидается строка')
        else: raise ValueError(f'{code}: неподдерживаемый тип {t}')


def role(pid):
    r=db.session.get(ProductConfigurationRole,pid)
    return r.role if r else 'WITHOUT_CONFIGURATOR'


def slots(template_id):
    return {s.code:s for s in AssemblySlot.query.filter_by(template_id=template_id).order_by(AssemblySlot.id).all()}


def check_candidate(slot,pid,qty,cache,template_id):
    card=get(ComponentCard,pid); p=card.product
    if pid==template_id or role(pid)=='CONFIGURABLE_TEMPLATE': raise ValueError('Шаблон нельзя включить в состав; сначала соберите вариант')
    if slot.class_id not in schema(p.classifier_class_id,cache)['ancestors']:
        raise ValueError(f'{slot.code}: требуется класс {slot.class_id}, выбран класс {p.classifier_class_id}')
    q=number(qty)
    if not slot.min_quantity<=q<=slot.max_quantity or q<=0 or q.as_tuple().exponent < -4 or (slot.unit.short_name=='шт' and q!=q.to_integral_value()): raise ValueError(f'{slot.code}: недопустимое количество')
    meta=schema(p.classifier_class_id,cache)
    # Проверяем базовую единицу класса, если она задана. ID двух БД не сопоставляем напрямую.
    base=meta['class_info'].get('base_ei')
    if base is not None:
        key=('unit',base)
        if key not in cache: cache[key]=request_classifier('GET',f'/api/unit/{base}')
        if cache[key]['short_name']!=slot.unit.short_name: raise ValueError(f'{slot.code}: единица позиции не совпадает с базовой единицей класса')
    validate_values(card.values,descriptors(p.classifier_class_id,cache))
    expand(p,{template_id}) # также проверяет циклы
    return card


def expand(p,path=None):
    path=set() if path is None else path
    if p.id_product in path or (p.base_product_id in path and db.session.get(AssemblySnapshot,p.id_product)):
        raise ValueError('Циклическое включение сборки')
    if len(path)>60: raise ValueError('Слишком глубокая спецификация')
    if role(p.id_product)=='CONFIGURABLE_TEMPLATE': raise ValueError('В состав включён незавершённый шаблон')
    saved=db.session.get(AssemblySnapshot,p.id_product)
    if saved is not None:
        def verify(node, branch):
            pid=node['product_id']
            if pid in branch: raise ValueError('Циклическое включение сохранённой сборки')
            for child in node['children']: verify(child,branch|{pid})
        verify(saved.tree,path)
        return deepcopy(saved.tree)
    children=[]
    for pos in BOMPosition.query.filter_by(parent_product_id=p.id_product).order_by(BOMPosition.id_position):
        q=number(pos.consumption); denom=number(pos.for_quantity)
        if q<=0 or denom<=0: raise ValueError('Некорректная норма расхода')
        child=expand(get(Product,pos.component_product_id),path|{p.id_product})
        child.update(quantity=str(q),for_quantity=str(denom),unit_id=pos.unit_id,unit=pos.unit.short_name)
        children.append(child)
    return dict(product_id=p.id_product,designation=p.designation,name=p.name,children=children)


# коэффициенты к базовой единице физической величины для сводной ведомости.
UNIT_FACTORS={'шт':('count',Decimal(1)),'кг':('mass',Decimal(1)), 'г':('mass',Decimal('0.001')), 'т':('mass',Decimal(1000)),
              'м':('length',Decimal(1)), 'мм':('length',Decimal('0.001')), 'см':('length',Decimal('0.01')), 'км':('length',Decimal(1000)),
              'л':('volume',Decimal(1)), 'мл':('volume',Decimal('0.001')), 'м³':('volume',Decimal(1000))}

def convert_quantity(value,source,target):
    if source==target: return value
    a=UNIT_FACTORS.get(source); b=UNIT_FACTORS.get(target)
    if not a or not b or a[0]!=b[0]: raise ValueError(f'Нельзя объединить нормы расхода в единицах {source} и {target}')
    return value*a[1]/b[1]

def documents(tree,quantity=1):
    total={}
    def walk(node,factor):
        for child in node['children']:
            q=factor*number(child['quantity'])/number(child['for_quantity'])
            if child['children']: walk(child,q)
            else:
                key=child['product_id']
                row=total.setdefault(key,dict(product_id=key,designation=child['designation'],name=child['name'],unit_id=child['unit_id'],unit=child['unit'],quantity=Decimal(0)))
                row['quantity']+=convert_quantity(q,child['unit'],row['unit'])
    walk(tree,number(quantity))
    return [{**r,'quantity':str(r['quantity'].normalize()) if r['quantity']%1 else str(int(r['quantity']))} for r in total.values()]

# размерность хранится как произведение степеней единиц нее смешиваем В и Вт
def dim(unit): return {unit:1} if unit else {}
def combine(a,b,sign=1):
    d=Counter(a); d.update({k:sign*v for k,v in b.items()}); return {k:v for k,v in d.items() if v}

def check_dimensions(node,env):
    if not isinstance(node,dict): return {}
    if 'arg' in node: return env[node['arg']]
    if 'const' in node: return {}
    op=node['op']
    if op=='if':
        check_dimensions(node['condition'],env); a=check_dimensions(node['then'],env); b=check_dimensions(node.get('else',True),env)
        if a!=b: raise ValueError('Несовместимые единицы ветвей if')
        return a
    ds=[check_dimensions(x,env) for x in node['args']]
    if op in ('add','sub','eq','ne','gt','ge','lt','le'):
        if any(d!=ds[0] for d in ds[1:]): raise ValueError(f'{op}: несовместимые единицы измерения {ds}')
        return ds[0] if op in ('add','sub') else {}
    if op in ('mul','div'):
        result=ds[0]
        for d in ds[1:]: result=combine(result,d,-1 if op=='div' else 1)
        return result
    if op=='in' and any(ds): raise ValueError('Для in используйте безразмерные перечисления')
    return {}


def source_meta(source,template,ss,cache):
    if not isinstance(source,dict): raise ValueError('Источник должен быть объектом')
    kind=source.get('kind')
    if kind=='constant':
        v=source.get('value'); t=_python_type(v)
        if t not in ('NUMBER','BOOLEAN','STRING','LIST'): raise ValueError('Некорректная константа')
        if t=='NUMBER': number(v)
        if t=='LIST':
            if not isinstance(v,list) or any(type(x) not in (str,int,float,bool) for x in v): raise ValueError('Некорректный список')
            for x in v:
                if type(x) in (int,float): number(x)
        u=source.get('unit')
        if u is not None and (t!='NUMBER' or type(u) is not str or not u): raise ValueError('Единица только для числовой константы')
        return t,dim(u)
    if kind=='root_parameter':
        p=descriptors(template.classifier_class_id,cache).get(source.get('parameter'))
    else:
        slot=ss.get(source.get('slot'))
        if slot is None: raise ValueError('Неизвестная позиция источника')
        if kind=='quantity': return 'NUMBER',{} # число изделий/норма; множитель
        if kind not in ('component_parameter','total'): raise ValueError('Неизвестный вид источника')
        p=descriptors(slot.class_id,cache).get(source.get('parameter'))
    if p is None: raise ValueError('Параметр отсутствует в классе позиции')
    t={'numeric':'NUMBER','integer':'NUMBER','boolean':'BOOLEAN','string':'STRING','enum':'STRING','enum_set':'LIST'}.get(p['value_type'])
    if t is None or (kind=='total' and t!='NUMBER'): raise ValueError('Неподдерживаемый тип источника')
    return t,dim(p['unit']['short_name'] if p.get('unit') and t=='NUMBER' else None)


def validate_binding(function,bindings,template,ss,cache,applies):
    if not isinstance(bindings,dict) or set(bindings)!={a.name for a in function.arguments}: raise ValueError('Нужны все формальные аргументы')
    if not isinstance(applies,list) or any(type(x) is not str or x not in ss or ss[x].required for x in applies): raise ValueError('applies_when: только необязательные позиции')
    types={}; dims={}
    for a in function.arguments:
        src=bindings[a.name]; t,d=source_meta(src,template,ss,cache)
        if a.data_type not in ('ANY',t): raise ValueError(f'{a.name}: тип {t} вместо {a.data_type}')
        if src.get('kind')=='component_parameter' and not ss[src['slot']].required and src['slot'] not in applies: raise ValueError('Для необязательного компонента укажите applies_when')
        types[a.name]=t; dims[a.name]=d
    expr=json.loads(function.expression_json)
    validate_expression(expr,set(types))
    if infer_expression_type(expr,types)!='BOOLEAN': raise ValueError('Правило должно возвращать BOOLEAN')
    check_dimensions(expr,dims)
    return expr


def decimal_literals(node):
    #вычисление равенства без погрешности двоичного флоат
    if type(node) is float: return number(node)
    if isinstance(node,list): return [decimal_literals(x) for x in node]
    if isinstance(node,dict): return {k:decimal_literals(v) for k,v in node.items()}
    return node


def check_draft(draft):
    template=get(Product,draft.template_id); ss=slots(draft.template_id); cache={}
    errors=[]; pending=[]; cards={}; results=[]
    if not ss: pending.append('В шаблоне нет позиций')
    legacy=draft.values.get('legacy_values',{})
    for tp in TemplateParameter.query.filter_by(template_product_id=draft.template_id,is_active=True):
        if tp.is_required and tp.parameter.code not in legacy: pending.append(f'Заполните параметр ЛР3 {tp.parameter.code}')
    try: validate_values(draft.values.get('attributes',{}),descriptors(template.classifier_class_id,cache))
    except ValueError as exc: pending.append(str(exc))
    if not schema(template.classifier_class_id,cache)['terminal']: errors.append('Класс шаблона перестал быть терминальным')
    for code in set(draft.selections)-set(ss): errors.append(f'Удалённая позиция {code}')
    for code,s in ss.items():
        sel=draft.selections.get(code)
        if sel is None:
            if s.required: pending.append(f'Выберите {s.name} ({code})')
            continue
        try: cards[code]=check_candidate(s,sel['product_id'],sel['quantity'],cache,draft.template_id)
        except (ValueError,LookupError) as exc: errors.append(str(exc))
    for rule in AssemblyRule.query.filter_by(template_id=draft.template_id).order_by(AssemblyRule.id):
        bindings={a.argument_name:json.loads(a.source_json) for a in rule.call.actual_arguments}
        item=dict(rule_id=rule.id,name=rule.name,message=rule.message,expression=json.loads(rule.call.function.expression_json),arguments={})
        if any(code not in draft.selections for code in rule.applies_when):
            results.append({**item,'status':'NOT_APPLICABLE'}); continue
        try:
            expr=validate_binding(rule.call.function,bindings,template,ss,cache,rule.applies_when)
            env={}; missing=[]
            for name,src in bindings.items():
                kind=src['kind']; code=src.get('slot'); card=cards.get(code); sel=draft.selections.get(code)
                t,d=source_meta(src,template,ss,cache)
                if kind=='constant': v=src['value']
                elif kind=='root_parameter': v=draft.values.get('attributes',{}).get(src['parameter'])
                elif not sel: v=0 if kind in ('quantity','total') and not ss[code].required else None
                elif not card: v=None
                elif kind=='quantity': v=number(sel['quantity'])
                else:
                    v=card.values.get(src['parameter'])
                    if v is not None:
                        # при переопределении значения берутся из конкретного класса, тип/единица общие
                        if t=='NUMBER': v=number(v)
                        if kind=='total': v=v*number(sel['quantity'])
                if v is None: missing.append(code or src.get('parameter')); continue
                if t=='NUMBER': v=number(v)
                env[name]=decimal_literals(v)
                item['arguments'][name]=dict(source=src,value=str(v) if isinstance(v,Decimal) else v,unit=d,product=card.product.to_dict() if card else None)
            if missing: results.append({**item,'status':'PENDING','missing':missing}); pending.extend(f'Правило {rule.name}: не хватает {x}' for x in missing); continue
            ok=evaluate(decimal_literals(expr),env)
            if type(ok) is not bool: raise ValueError('Результат не BOOLEAN')
            computed=None
            if isinstance(expr,dict) and expr.get('op') in ('eq','ne','gt','ge','lt','le','in'):
                operands=[evaluate(decimal_literals(x),env) for x in expr['args']]
                computed={'operator':expr['op'],'operands':[str(x) if isinstance(x,Decimal) else x for x in operands]}
            results.append({**item,'status':'PASS' if ok else 'FAIL','result':ok,'computed':computed})
            if not ok: errors.append(rule.message)
        except (ValueError,ArithmeticError,LookupError,KeyError) as exc:
            results.append({**item,'status':'ERROR','error':str(exc)}); errors.append(f'{rule.name}: {exc}')
    return dict(valid=not errors and not pending,errors=errors,pending=pending,rules=results)
