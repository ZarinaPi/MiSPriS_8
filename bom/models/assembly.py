#таблицы для ДР4
from ..database import db

class ComponentCard(db.Model):
    __tablename__ = 'lr4_component_cards'
    product_id = db.Column(db.Integer, db.ForeignKey('products.id_product'), primary_key=True)
    manufacturer = db.Column(db.String(150), nullable=False)
    values = db.Column(db.JSON, nullable=False)
    product = db.relationship('Product')

class AssemblyTemplate(db.Model):
    __tablename__ = 'lr4_templates'
    product_id = db.Column(db.Integer, db.ForeignKey('products.id_product'), primary_key=True)
    product = db.relationship('Product')

class AssemblySlot(db.Model):
    __tablename__ = 'lr4_slots'
    id = db.Column(db.Integer, primary_key=True)
    template_id = db.Column(db.Integer, db.ForeignKey('lr4_templates.product_id'), nullable=False)
    code = db.Column(db.String(60), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    class_id = db.Column(db.Integer, nullable=False) # внешний ID Classifier
    required = db.Column(db.Boolean, nullable=False)
    min_quantity = db.Column(db.Numeric(12,4), nullable=False)
    max_quantity = db.Column(db.Numeric(12,4), nullable=False)
    unit_id = db.Column(db.Integer, db.ForeignKey('ei.id_ei'), nullable=False)
    unit = db.relationship('Unit')
    __table_args__ = (db.UniqueConstraint('template_id','code'),)
    def to_dict(self):
        return dict(id=self.id, code=self.code, name=self.name, class_id=self.class_id,
                    required=self.required, min_quantity=float(self.min_quantity),
                    max_quantity=float(self.max_quantity), unit_id=self.unit_id, unit=self.unit.short_name)

class AssemblyRule(db.Model):
    __tablename__ = 'lr4_rules'
    id = db.Column(db.Integer, primary_key=True)
    template_id = db.Column(db.Integer, db.ForeignKey('lr4_templates.product_id'), nullable=False)
    call_id = db.Column(db.Integer, db.ForeignKey('cfg_function_calls.id_call'), nullable=False, unique=True)
    name = db.Column(db.String(150), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    # перечисленные позиции должны присутствовать, иначе правило неприменимо
    applies_when = db.Column(db.JSON, nullable=False, default=list)
    call = db.relationship('FunctionCall')
    def to_dict(self):
        return dict(id=self.id,name=self.name,message=self.message,applies_when=self.applies_when,call=self.call.to_dict())

class AssemblyDraft(db.Model):
    __tablename__ = 'lr4_drafts'
    id = db.Column(db.Integer, primary_key=True)
    template_id = db.Column(db.Integer, db.ForeignKey('lr4_templates.product_id'), nullable=False)
    selections = db.Column(db.JSON, nullable=False, default=dict)
    values = db.Column(db.JSON, nullable=False, default=dict)
    # если не null, черновик завершён
    variant_id = db.Column(db.Integer, db.ForeignKey('products.id_product'), unique=True)

class AssemblySnapshot(db.Model):
    __tablename__ = 'lr4_snapshots'
    product_id = db.Column(db.Integer, db.ForeignKey('products.id_product'), primary_key=True)
    template_id = db.Column(db.Integer, db.ForeignKey('lr4_templates.product_id'), nullable=False)
    selections = db.Column(db.JSON, nullable=False)
    tree = db.Column(db.JSON, nullable=False)
    report = db.Column(db.JSON, nullable=False)
