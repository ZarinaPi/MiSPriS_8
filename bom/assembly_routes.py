#ЛР4 API библиотеки, скелетных спецификаций, правил, черновиков и документов
import uuid
import json
from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError
from .database import db
from .models.product import Product
from .models.product_classifier import ProductClassifier
from .models.unit import Unit
from .models.bom_position import BOMPosition
from .models.assembly import ComponentCard, AssemblyTemplate, AssemblySlot, AssemblyRule, AssemblyDraft, AssemblySnapshot
from .models.order_configuration import (ProductConfigurationRole, ConstraintFunction, FunctionCall,
    FunctionActualArgument, TemplateParameter, ProductConstraint)
from .services.classifier_client import ClassifierError
from .services.configuration_engine import check_variant
from .order_configuration_routes import _store_parameter_value, _template_parameter_map
from .services.assembly_engine import (get, number, schema, descriptors, validate_values, role, slots,
    check_candidate, expand, documents, validate_binding, check_draft)

bp=Blueprint('lr4',__name__,url_prefix='/api/lr4')

@bp.errorhandler(ValueError)
@bp.errorhandler(LookupError)
@bp.errorhandler(IntegrityError)
@bp.errorhandler(ClassifierError)
def error(exc):
    db.session.rollback()
    status=exc.status if isinstance(exc,ClassifierError) else 404 if isinstance(exc,LookupError) else 409 if isinstance(exc,IntegrityError) else 400
    return jsonify(error='Конфликт данных' if isinstance(exc,IntegrityError) else str(exc)),status

@bp.get('/units')
def list_units():
    return jsonify(units=[u.to_dict() for u in Unit.query.order_by(Unit.name).all()])

def data():
    d=request.get_json(silent=True)
    if not isinstance(d,dict): raise ValueError('Ожидается JSON-объект')
    return d

def text(d,k,n=150):
    v=d.get(k)
    if not isinstance(v,str) or not v.strip() or len(v.strip())>n: raise ValueError(f'Некорректное поле {k}')
    return v.strip()

def ident(v):
    if type(v) is not int or v<=0: raise ValueError('ID должен быть положительным целым')
    return v

def new_product(d,types):
    cid=ident(d.get('class_id')); meta=schema(cid,{})
    typ=d.get('product_type')
    if typ not in types: raise ValueError(f'Допустимые product_type: {types}')
    local=get(ProductClassifier,ident(d.get('classifier_id')))
    price=number(d.get('price',0))
    if price<0 or price>9999999999: raise ValueError('Недопустимая цена')
    return Product(name=text(d,'name'),designation=text(d,'designation',100),product_type=typ,
                   classifier_id=local.id_classifier,classifier_class_id=cid,price=price),meta

def card_json(card,cache):
    p=card.product; params=descriptors(p.classifier_class_id,cache)
    groups={}
    for code,meta in params.items():
        groups.setdefault(meta.get('group') or 'Без группы',[]).append({**meta,'value':card.values.get(code)})
    return dict(product=p.to_dict(),manufacturer=card.manufacturer,role=role(p.id_product),values=card.values,groups=groups)

@bp.post('/components')
def create_component():
    d = data()
    p, meta = new_product(d, ('part', 'material', 'assembly', 'complex'))

    values = d.get('values', {})
    validate_values(
        values,
        {x['code']: x for x in meta['parameters']}
    )

    db.session.add(p)
    db.session.flush()

    card = ComponentCard(
        product_id=p.id_product,
        product=p,
        manufacturer=text(d, 'manufacturer'),
        values=values
    )

    db.session.add(card)

    db.session.add(
        ProductConfigurationRole(
            product_id=p.id_product,
            role='WITHOUT_CONFIGURATOR'
        )
    )

    db.session.flush()

    result = card_json(card, {p.classifier_class_id: meta})

    db.session.commit()

    return jsonify(result), 201

@bp.get('/components/<int:pid>')
def component(pid): return jsonify(card_json(get(ComponentCard,pid),{}))

@bp.put('/components/<int:pid>/values')
def update_component(pid):
    card=get(ComponentCard,pid)
    if role(pid)=='CONFIGURATION_VARIANT': raise ValueError('Характеристики сохранённого варианта неизменяемы через LR4')
    d=data(); validate_values(d.get('values'),descriptors(card.product.classifier_class_id,{}))
    if 'price' in d:
        price=number(d['price'])
        if price<0 or price>9999999999: raise ValueError('Недопустимая цена')
        card.product.price=price
    card.values=d['values']; result=card_json(card,{}); db.session.commit(); return jsonify(result)

@bp.get('/components')
def library():
    cid=request.args.get('class_id',type=int); cache={}; filters=json.loads(request.args.get('filters','{}'))
    if not isinstance(filters,dict): raise ValueError('filters должен быть JSON-объектом')
    if cid is not None: schema(cid,cache)
    items=[]
    for card in ComponentCard.query.order_by(ComponentCard.product_id):
        p=card.product
        if p is None or role(p.id_product)=='CONFIGURABLE_TEMPLATE': continue
        if cid is not None and cid not in schema(p.classifier_class_id,cache)['ancestors']: continue
        if not all(k in card.values and card.values[k]==v for k,v in filters.items()): continue
        items.append(card_json(card,cache))
    return jsonify(components=items)

@bp.post('/templates')
def create_template():
    d=data(); p,meta=new_product(d,('assembly','complex'))
    if not meta['terminal']: raise ValueError('Шаблон назначается терминальному классу')
    source=d.get('source_template_id')
    if source is not None:
        src=get(Product,ident(source))
        if role(src.id_product)!='CONFIGURABLE_TEMPLATE': raise ValueError('Исходное изделие не шаблон ЛР3')
        if src.classifier_class_id is not None and src.classifier_class_id not in meta['ancestors']: raise ValueError('Новый класс должен наследовать исходный')
        p.base_product_id=source
    db.session.add(p); db.session.flush(); pid=p.id_product
    db.session.add(AssemblyTemplate(product_id=pid)); db.session.add(ProductConfigurationRole(product_id=pid,role='CONFIGURABLE_TEMPLATE'))
    if source is not None:
        # Копируются описания параметров и связи с неизменёнными функциями ЛР3, но не фиксированный BOM.
        for old in TemplateParameter.query.filter_by(template_product_id=source):
            db.session.add(TemplateParameter(template_product_id=pid,parameter_id=old.parameter_id,is_required=old.is_required,
                min_value=old.min_value,max_value=old.max_value,display_order=old.display_order,is_active=old.is_active))
        for old in ProductConstraint.query.filter_by(template_product_id=source):
            db.session.add(ProductConstraint(template_product_id=pid,call_id=old.call_id,description=old.description,error_message=old.error_message,is_active=old.is_active))
    db.session.commit(); return jsonify(template=p.to_dict(),source_template_id=source),201

@bp.get('/templates')
def templates(): return jsonify(templates=[t.product.to_dict() for t in AssemblyTemplate.query.order_by(AssemblyTemplate.product_id)])

@bp.get('/templates/<int:tid>')
def template(tid):
    t=get(AssemblyTemplate,tid); cache={}
    return jsonify(template=t.product.to_dict(),schema=schema(t.product.classifier_class_id,cache),
                   slots=[s.to_dict() for s in slots(tid).values()],rules=[r.to_dict() for r in AssemblyRule.query.filter_by(template_id=tid)],
                   legacy_parameters=[{**p.to_dict(), "allowed_values": [v.to_dict() for v in p.parameter.enumeration.values] if p.parameter.enumeration else None} for p in _template_parameter_map(tid).values()])

@bp.patch('/templates/<int:tid>')
def update_template(tid):
    p=get(AssemblyTemplate,tid).product
    d=data()
    if set(d)-{'name','designation','price'}:
        raise ValueError('Можно изменить название, обозначение и цену шаблона')
    if 'name' in d: p.name=text(d,'name')
    if 'designation' in d: p.designation=text(d,'designation',100)
    if 'price' in d:
        price=number(d['price'])
        if price<0 or price>9999999999: raise ValueError('Недопустимая цена')
        p.price=price
    db.session.commit()
    return jsonify(template=p.to_dict())


def slot_fields(d):
    cid=ident(d.get('class_id')); schema(cid,{})
    u=get(Unit,ident(d.get('unit_id')))
    low=number(d.get('min_quantity',1)); high=number(d.get('max_quantity',low))
    required=d.get('required',True)
    if type(required) is not bool or low<=0 or high<low or high>99999999 or (u.short_name=='шт' and (low%1 or high%1)) or low.as_tuple().exponent < -4 or high.as_tuple().exponent < -4:
        raise ValueError('Недопустимые границы количества')
    return dict(name=text(d,'name'),class_id=cid,required=required,min_quantity=low,max_quantity=high,unit_id=u.id_ei)


@bp.post('/templates/<int:tid>/slots')
def add_slot(tid):
    get(AssemblyTemplate,tid); d=data()
    s=AssemblySlot(template_id=tid,code=text(d,'code',60),**slot_fields(d))
    db.session.add(s); db.session.commit(); return jsonify(slot=s.to_dict()),201

@bp.patch('/templates/<int:tid>/slots/<int:sid>')
def update_slot(tid,sid):
    t=get(AssemblyTemplate,tid); s=get(AssemblySlot,sid); d=data()
    if s.template_id!=tid: raise LookupError('Позиция другого шаблона')
    if set(d)-{'name','class_id','required','min_quantity','max_quantity','unit_id','code'} or d.get('code',s.code)!=s.code:
        raise ValueError('Код существующей позиции изменять нельзя')
    merged={**s.to_dict(),**d}
    for key,value in slot_fields(merged).items(): setattr(s,key,value)
    db.session.flush()
    ss=slots(tid)
    for rule in AssemblyRule.query.filter_by(template_id=tid):
        bindings={a.argument_name:json.loads(a.source_json) for a in rule.call.actual_arguments}
        try:
            validate_binding(rule.call.function,bindings,t.product,ss,{},rule.applies_when)
        except ValueError as exc:
            raise ValueError(f'Изменение нарушает правило «{rule.name}»: {exc}') from exc
    db.session.refresh(s)
    db.session.commit()
    return jsonify(slot=s.to_dict())


@bp.get('/templates/<int:tid>/slots/<string:code>/candidates')
def candidates(tid,code):
    get(AssemblyTemplate,tid); s=slots(tid).get(code)
    if s is None: raise LookupError('Позиция не найдена')
    cache={}; result=[]
    for card in ComponentCard.query.order_by(ComponentCard.product_id):
        try: check_candidate(s,card.product_id,s.min_quantity,cache,tid)
        except (ValueError,LookupError): continue
        result.append(card_json(card,cache))
    return jsonify(slot=s.to_dict(),components=result)

@bp.post('/templates/<int:tid>/rules')
def add_rule(tid):
    t=get(AssemblyTemplate,tid); d=data(); f=get(ConstraintFunction,ident(d.get('function_id')))
    bindings=d.get('bindings'); applies=d.get('applies_when',[])
    validate_binding(f,bindings,t.product,slots(tid),{},applies)
    name=text(d,'name'); message=text(d,'message',500)
    call=FunctionCall(function_id=f.id_function,name=name[:120]); db.session.add(call); db.session.flush()
    for arg,src in bindings.items(): db.session.add(FunctionActualArgument(call_id=call.id_call,argument_name=arg,source_json=json.dumps(src,ensure_ascii=False)))
    rule=AssemblyRule(template_id=tid,call_id=call.id_call,name=name,message=message,applies_when=applies)
    db.session.add(rule); db.session.commit(); return jsonify(rule=rule.to_dict()),201

@bp.patch('/templates/<int:tid>/rules/<int:rid>')
def update_rule(tid,rid):
    t=get(AssemblyTemplate,tid); rule=get(AssemblyRule,rid); d=data()
    if rule.template_id!=tid: raise LookupError('Правило другого шаблона')
    call=rule.call
    f=get(ConstraintFunction,ident(d.get('function_id',call.function_id)))
    bindings=d.get('bindings',{a.argument_name:json.loads(a.source_json) for a in call.actual_arguments})
    applies=d.get('applies_when',rule.applies_when)
    validate_binding(f,bindings,t.product,slots(tid),{},applies)
    name=text({'name':d.get('name',rule.name)},'name')
    message=text({'message':d.get('message',rule.message)},'message',500)
    rule.name=name; rule.message=message; rule.applies_when=applies
    call.name=name[:120]; call.function=f
    call.actual_arguments.clear()
    db.session.flush()
    for arg,src in bindings.items():
        call.actual_arguments.append(FunctionActualArgument(argument_name=arg,source_json=json.dumps(src,ensure_ascii=False)))
    db.session.commit()
    return jsonify(rule=rule.to_dict())


@bp.delete('/templates/<int:tid>/rules/<int:rid>')
def delete_rule(tid,rid):
    rule=get(AssemblyRule,rid)
    if rule.template_id!=tid: raise LookupError('Правило другого шаблона')
    call=rule.call; db.session.delete(rule); db.session.flush(); db.session.delete(call); db.session.commit(); return jsonify(deleted=rid)

def draft_json(d):
    return dict(id=d.id,template_id=d.template_id,selections=d.selections,values=d.values,variant_id=d.variant_id,validation=check_draft(d))

def editable(did):
    d=get(AssemblyDraft,did)
    if d.variant_id is not None: raise ValueError('Черновик уже завершён')
    return d

def validate_root_values(tid,attributes,legacy):
    t=get(AssemblyTemplate,tid)
    params=descriptors(t.product.classifier_class_id,{})
    if not isinstance(attributes,dict) or not isinstance(legacy,dict) or set(legacy)-set(_template_parameter_map(tid)): raise ValueError('Некорректные параметры варианта')
    merged=dict(attributes)
    for code in set(params)&set(legacy):
        if code in merged and merged[code]!=legacy[code]: raise ValueError(f'{code}: характеристики Classifier и ЛР3 противоречат друг другу')
        merged[code]=legacy[code]
    validate_values(merged,params,partial=True)
    return merged

@bp.post('/templates/<int:tid>/drafts')
def create_draft(tid):
    get(AssemblyTemplate,tid); d=data(); attrs=d.get('attributes',{}); legacy=d.get('legacy_values',{})
    attrs=validate_root_values(tid,attrs,legacy)
    row=AssemblyDraft(template_id=tid,selections={},values={'attributes':attrs,'legacy_values':legacy}); db.session.add(row); db.session.flush()
    result=draft_json(row); db.session.commit(); return jsonify(result),201

@bp.get('/drafts/<int:did>')
def get_draft(did):
    d=get(AssemblyDraft,did)
    if d.variant_id:
        snap=get(AssemblySnapshot,d.variant_id)
        return jsonify(id=d.id,template_id=d.template_id,selections=d.selections,values=d.values,variant_id=d.variant_id,validation=snap.report)
    return jsonify(draft_json(d))

@bp.put('/drafts/<int:did>/values')
def set_values(did):
    d=editable(did); v=data(); attrs=v.get('attributes',d.values.get('attributes',{})); legacy=v.get('legacy_values',d.values.get('legacy_values',{}))
    if 'attributes' not in v and 'legacy_values' in v:
        attrs={k:x for k,x in attrs.items() if k not in d.values.get('legacy_values',{})}
    attrs=validate_root_values(d.template_id,attrs,legacy); d.values={'attributes':attrs,'legacy_values':legacy}
    result=draft_json(d); db.session.commit(); return jsonify(result)

@bp.put('/drafts/<int:did>/slots/<string:code>')
def choose(did,code):
    d=editable(did); s=slots(d.template_id).get(code)
    if s is None: raise LookupError('Позиция не найдена')
    v=data(); pid=ident(v.get('product_id')); q=number(v.get('quantity',s.min_quantity))
    if q.as_tuple().exponent < -4: raise ValueError('Максимум 4 знака после запятой')
    check_candidate(s,pid,q,{},d.template_id)
    d.selections={**d.selections,code:{'product_id':pid,'quantity':str(q)}}
    result=draft_json(d); db.session.commit(); return jsonify(result)

@bp.delete('/drafts/<int:did>/slots/<string:code>')
def remove(did,code):
    d=editable(did)
    if code not in slots(d.template_id): raise LookupError('Позиция не найдена')
    d.selections={k:v for k,v in d.selections.items() if k!=code}
    result=draft_json(d); db.session.commit(); return jsonify(result)

@bp.post('/drafts/<int:did>/finalize')
def finalize(did):
    d=editable(did); payload=data(); report=check_draft(d)
    if not report['valid']: return jsonify(validation=report,error='Сборка не завершена'),422
    t=get(Product,d.template_id); ss=slots(d.template_id)
    p=Product(name=text({'name':payload.get('name',t.name+' — вариант')},'name'),designation='LR4-'+uuid.uuid4().hex.upper(),
        product_type=t.product_type,classifier_id=t.classifier_id,classifier_class_id=t.classifier_class_id,base_product_id=t.id_product,price=t.price)
    db.session.add(p); db.session.flush(); pid=p.id_product
    db.session.add(ProductConfigurationRole(product_id=pid,role='CONFIGURATION_VARIANT',template_product_id=t.id_product))
    with db.session.no_autoflush:
        for code,value in d.values.get('legacy_values',{}).items():
            tp=_template_parameter_map(t.id_product).get(code)
            if tp is None: raise ValueError(f'Неизвестный параметр ЛР3 {code}')
            _store_parameter_value(pid,tp.parameter,value)
    db.session.flush(); legacy=check_variant(pid)
    if not legacy['valid']:
        db.session.rollback(); return jsonify(error='Нарушены ограничения ЛР3',legacy=legacy,validation=report),422
    for code,sel in d.selections.items():
        s=ss[code]; db.session.add(BOMPosition(parent_product_id=pid,component_product_id=sel['product_id'],consumption=number(sel['quantity']),for_quantity=1,is_base=True,unit_id=s.unit_id))
    manufacturer=text({'manufacturer':payload.get('manufacturer','Индивидуальная сборка')},'manufacturer')
    db.session.add(ComponentCard(product_id=pid,manufacturer=manufacturer,values=d.values.get('attributes',{})))
    db.session.flush(); tree=expand(p); materials=documents(tree); report['legacy']=legacy
    db.session.add(AssemblySnapshot(product_id=pid,template_id=t.id_product,selections=d.selections,tree=tree,report=report)); d.variant_id=pid
    db.session.commit(); return jsonify(variant=p.to_dict(),validation=report,tree=tree,materials=materials),201

@bp.get('/variants/<int:pid>')
def variant(pid):
    snap=get(AssemblySnapshot,pid); q=number(request.args.get('quantity','1'))
    if q<=0: raise ValueError('Количество должно быть положительным')
    return jsonify(product=get(Product,pid).to_dict(),template_id=snap.template_id,selections=snap.selections,tree=snap.tree,materials=documents(snap.tree,q),validation=snap.report)

@bp.get('/drafts')
def list_drafts():
    return jsonify(drafts=[dict(id=d.id,template_id=d.template_id,variant_id=d.variant_id) for d in AssemblyDraft.query.order_by(AssemblyDraft.id.desc())])

@bp.get('/variants')
def list_variants():
    return jsonify(variants=[get(Product,s.product_id).to_dict() for s in AssemblySnapshot.query.order_by(AssemblySnapshot.product_id.desc())])
