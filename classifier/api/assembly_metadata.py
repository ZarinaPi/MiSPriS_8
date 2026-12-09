#метаданные комплектующих на основе существующего классификатора
from flask import Blueprint, jsonify, request
from database import db
from models.car_class import CarClass
from models.parameter import Parameter, ClassParameter, ParameterGroup
from models.enumeration import Enumeration
from models.unit import Unit
from sqlalchemy.exc import IntegrityError
import math

bp = Blueprint('assembly_metadata', __name__, url_prefix='/api/lr4')

class EnumSubset(db.Model):
    __tablename__ = 'lr4_enum_subsets'
    class_id = db.Column(db.Integer, db.ForeignKey('car_classes.id_class'), primary_key=True)
    parameter_id = db.Column(db.Integer, db.ForeignKey('parameters.id_param'), primary_key=True)
    allowed = db.Column(db.JSON, nullable=False)

def get(model, key):
    row = db.session.get(model, key)
    if row is None:
        raise LookupError(f'{model.__name__}: {key} не найден')
    return row

def data():
    value = request.get_json(silent=True)
    if not isinstance(value, dict): raise ValueError('Ожидается JSON-объект')
    return value

@bp.errorhandler(ValueError)
@bp.errorhandler(LookupError)
@bp.errorhandler(IntegrityError)
def error(exc):
    db.session.rollback()
    return jsonify(error=str(exc) if not isinstance(exc, IntegrityError) else 'Конфликт данных'), 404 if isinstance(exc, LookupError) else 409 if isinstance(exc, IntegrityError) else 400

def lineage(clazz):
    seen = set()
    while clazz:
        if clazz.id_class in seen: raise ValueError('Цикл в классификаторе')
        seen.add(clazz.id_class)
        yield clazz
        clazz = get(CarClass, clazz.main_class) if clazz.main_class is not None else None

@bp.get('/classes/<int:cid>/schema')
def schema(cid):
    clazz = get(CarClass, cid)
    parents = list(lineage(clazz))
    params = {}
    for node in parents:
        for link in node.linked_params:
            p = link.parameter
            if p is None: raise ValueError('Повреждённая связь параметра')
            if p.code in params: continue
            item = p.to_dict()
            subset = db.session.get(EnumSubset, (node.id_class, p.id_param))
            allowed = [v.value for v in p.enumeration.values] if p.enumeration else None
            if subset is not None and allowed is not None:
                allowed = [v for v in allowed if v in subset.allowed]
            item.update(is_required=bool(link.is_required), min_value=link.min_value,
                        max_value=link.max_value, group=link.group.name if link.group else None,
                        allowed_values=allowed, defined_at=node.id_class, sort_order=link.sort_order)
            params[p.code] = item
    return jsonify(class_info=clazz.to_dict(), terminal=not bool(clazz.children),
                   ancestors=[p.id_class for p in parents], parameters=list(params.values()))

@bp.post('/parameters')
def create_parameter():
    #справочник parameters общий
    d = data(); vt = d.get('value_type')
    if vt not in ('numeric','integer','string','boolean','enum','enum_set'): raise ValueError('Неизвестный тип')
    for k in ('code','name'):
        if not isinstance(d.get(k), str) or not d[k].strip() or len(d[k]) > (50 if k=='code' else 100): raise ValueError(f'Некорректное поле {k}')
    uid = d.get('unit_id'); eid = d.get('enum_id')
    if uid is not None: get(Unit, uid)
    if vt in ('enum','enum_set'): get(Enumeration, eid)
    elif eid is not None: raise ValueError('enum_id только для enum/enum_set')
    p = Parameter(code=d['code'], name=d['name'], value_type=vt, unit_id=uid, enum_id=eid, description=d.get('description',''))
    db.session.add(p); db.session.commit()
    return jsonify(parameter=p.to_dict()), 201

@bp.put('/classes/<int:cid>/parameters/<int:pid>')
def set_link(cid,pid):
    #новая/переопределённая связь класса; существующие записи по умолчанию не трогаем
    clazz=get(CarClass,cid); p=get(Parameter,pid); d=data()
    low, high = d.get('min_value'), d.get('max_value')
    for x in (low,high):
        if x is not None and (p.value_type not in ('numeric','integer') or type(x) not in (int,float) or not math.isfinite(x)):
            raise ValueError('Границы только для конечных чисел')
    if low is not None and high is not None and low>high: raise ValueError('min > max')
    required=d.get('is_required',False)
    if type(required) is not bool: raise ValueError('is_required должен быть boolean')
    gid=d.get('id_group')
    if gid is not None and get(ParameterGroup,gid).id_class not in [n.id_class for n in lineage(clazz)]: raise ValueError('Группа другого класса')
    allowed=d.get('allowed_values')
    if allowed is not None:
        if p.value_type not in ('enum','enum_set') or not isinstance(allowed,list) or not allowed or any(type(v) is not str or v not in [e.value for e in p.enumeration.values] for v in allowed): raise ValueError('Недопустимое подмножество перечисления')
    link=db.session.get(ClassParameter,(cid,pid))
    if link is None:
        link=ClassParameter(id_class=cid,id_param=pid); db.session.add(link)
    link.min_value=low; link.max_value=high; link.is_required=required; link.id_group=gid
    link.sort_order=d.get('sort_order',0)
    old=db.session.get(EnumSubset,(cid,pid))
    if allowed is not None:
        if old is None: db.session.add(EnumSubset(class_id=cid,parameter_id=pid,allowed=allowed))
        else: old.allowed=allowed
    elif old is not None: db.session.delete(old)
    db.session.commit(); return schema(cid)
