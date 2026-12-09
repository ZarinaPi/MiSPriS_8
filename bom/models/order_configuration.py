from datetime import datetime, date
from decimal import Decimal
from ..database import db


class Organization(db.Model):
    __tablename__ = "organizations"
    id_organization = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    inn = db.Column(db.String(12), unique=True)
    address = db.Column(db.String(300))
    phone = db.Column(db.String(30))
    email = db.Column(db.String(120))
    organization_type = db.Column(db.String(20), nullable=False)  # CUSTOMER / SUPPLIER

    __table_args__ = (
        db.CheckConstraint(
            "organization_type IN ('CUSTOMER','SUPPLIER','BOTH')",
            name="ck_org_type",
        ),
    )

    def to_dict(self):
        return {
            "id_organization": self.id_organization, "name": self.name,
            "inn": self.inn, "address": self.address, "phone": self.phone,
            "email": self.email, "organization_type": self.organization_type,
        }

#роль изделия в конфигураторе (типовое иззелие, вариант исполнения или без конфиг)
class ProductConfigurationRole(db.Model):
    __tablename__ = "product_configuration_roles"
    product_id = db.Column(db.Integer, db.ForeignKey("products.id_product"), primary_key=True)
    role = db.Column(db.String(30), nullable=False)
    template_product_id = db.Column(db.Integer, db.ForeignKey("products.id_product"))
    product = db.relationship("Product", foreign_keys=[product_id])
    template = db.relationship("Product", foreign_keys=[template_product_id])

    __table_args__ = (
        db.CheckConstraint(
            "role IN ('WITHOUT_CONFIGURATOR','CONFIGURABLE_TEMPLATE','CONFIGURATION_VARIANT')",
            name="ck_product_config_role",
        ),
    )


#перечисления (тип топлива, коробка передач и тд)
class Enumeration(db.Model):
    __tablename__ = "cfg_enumerations"
    id_enumeration = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(60), nullable=False, unique=True)
    name = db.Column(db.String(120), nullable=False)
    values = db.relationship("EnumerationValue", back_populates="enumeration",
                              cascade="all, delete-orphan", order_by="EnumerationValue.sort_order")

    def to_dict(self):
        return {"id_enumeration": self.id_enumeration, "code": self.code,
                "name": self.name, "values": [v.to_dict() for v in self.values]}

#значения перечислений выше 
class EnumerationValue(db.Model):
    __tablename__ = "cfg_enumeration_values"
    id_value = db.Column(db.Integer, primary_key=True)
    enumeration_id = db.Column(db.Integer, db.ForeignKey("cfg_enumerations.id_enumeration"), nullable=False)
    code = db.Column(db.String(60), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    enumeration = db.relationship("Enumeration", back_populates="values")
    __table_args__ = (
        db.UniqueConstraint("enumeration_id", "code", name="uq_enum_value_code"),
        db.UniqueConstraint("enumeration_id", "name", name="uq_enum_value_name"),
    )

    def to_dict(self):
        return {"id_value": self.id_value, "code": self.code, "name": self.name,
                "sort_order": self.sort_order}

#параметр конфигурации, что представляет собой характеристика изделия
class ConfigurationParameter(db.Model):
    __tablename__ = "cfg_parameters"
    id_parameter = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(60), nullable=False, unique=True)
    name = db.Column(db.String(120), nullable=False)
    data_type = db.Column(db.String(20), nullable=False)  # INTEGER/REAL/STRING/BOOLEAN/ENUM
    unit_id = db.Column(db.Integer, db.ForeignKey("ei.id_ei"))
    enumeration_id = db.Column(db.Integer, db.ForeignKey("cfg_enumerations.id_enumeration"), nullable=True)
    description = db.Column(db.Text)
    unit = db.relationship("Unit")
    enumeration = db.relationship("Enumeration")
    __table_args__ = (
        db.CheckConstraint(
            "data_type IN ('INTEGER','REAL','STRING','BOOLEAN','ENUM')",
            name="ck_cfg_parameter_type",
        ),
    )

    def to_dict(self):
        return {"id_parameter": self.id_parameter, "code": self.code, "name": self.name,
                "data_type": self.data_type, "unit_id": self.unit_id,
                "unit": self.unit.short_name if self.unit else None,
                "enumeration_id": self.enumeration_id,
                "enumeration": self.enumeration.code if self.enumeration else None,
                "description": self.description}

# у разных шаблонов - разный шаблон конфигурации
# состав параметров конфигурации шаблона
class TemplateParameter(db.Model):
    __tablename__ = "cfg_template_parameters"
    id = db.Column(db.Integer, primary_key=True)
    template_product_id = db.Column(db.Integer, db.ForeignKey("products.id_product"), nullable=False)
    parameter_id = db.Column(db.Integer, db.ForeignKey("cfg_parameters.id_parameter"), nullable=False)
    is_required = db.Column(db.Boolean, nullable=False, default=True)
    min_value = db.Column(db.Numeric(18, 6))
    max_value = db.Column(db.Numeric(18, 6))
    display_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    parameter = db.relationship("ConfigurationParameter")
    template = db.relationship("Product", foreign_keys=[template_product_id])
    __table_args__ = (
        db.UniqueConstraint("template_product_id", "parameter_id", name="uq_template_parameter"),
        db.CheckConstraint("min_value IS NULL OR max_value IS NULL OR min_value <= max_value",
                           name="ck_template_param_bounds"),
    )

    def to_dict(self):
        return {"id": self.id, "template_product_id": self.template_product_id,
                "parameter": self.parameter.to_dict(), "is_required": self.is_required,
                "min_value": str(self.min_value) if self.min_value is not None else None,
                "max_value": str(self.max_value) if self.max_value is not None else None,
                "display_order": self.display_order, "is_active": self.is_active}


#значение параметра варианта исполнения
class VariantParameterValue(db.Model):
    __tablename__ = "cfg_variant_values"
    id = db.Column(db.Integer, primary_key=True)
    variant_product_id = db.Column(db.Integer, db.ForeignKey("products.id_product"), nullable=False)
    parameter_id = db.Column(db.Integer, db.ForeignKey("cfg_parameters.id_parameter"), nullable=False)
    value_integer = db.Column(db.Integer)
    value_real = db.Column(db.Numeric(18, 6))
    value_string = db.Column(db.String(500))
    value_boolean = db.Column(db.Boolean)
    enum_value_id = db.Column(db.Integer, db.ForeignKey("cfg_enumeration_values.id_value"))
    parameter = db.relationship("ConfigurationParameter")
    enum_value = db.relationship("EnumerationValue")
    __table_args__ = (
        db.UniqueConstraint("variant_product_id", "parameter_id", name="uq_variant_parameter_value"),
        db.CheckConstraint(
            """
            (CASE WHEN value_integer IS NOT NULL THEN 1 ELSE 0 END) +
            (CASE WHEN value_real IS NOT NULL THEN 1 ELSE 0 END) +
            (CASE WHEN value_string IS NOT NULL THEN 1 ELSE 0 END) +
            (CASE WHEN value_boolean IS NOT NULL THEN 1 ELSE 0 END) +
            (CASE WHEN enum_value_id IS NOT NULL THEN 1 ELSE 0 END) = 1
            """,
            name="ck_variant_exactly_one_value",
        ),
    )

# метод автоматически определяетиз какого поля  нужно достать значение
    def value(self):
        ptype = self.parameter.data_type
        if ptype == "INTEGER": return self.value_integer
        if ptype == "REAL": return float(self.value_real) if self.value_real is not None else None
        if ptype == "STRING": return self.value_string
        if ptype == "BOOLEAN": return self.value_boolean
        if ptype == "ENUM": return self.enum_value.name if self.enum_value else None
        return None

    def to_dict(self):
        return {"parameter_code": self.parameter.code, "parameter_name": self.parameter.name,
                "data_type": self.parameter.data_type, "value": self.value(),
                "unit": self.parameter.unit.short_name if self.parameter.unit else None}


# универсальная функция ограничения
class ConstraintFunction(db.Model):

    __tablename__ = "cfg_functions"
    id_function = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(60), nullable=False, unique=True)
    name = db.Column(db.String(150), nullable=False)
    result_type = db.Column(db.String(20), nullable=False, default="BOOLEAN")
    expression_json = db.Column(db.Text, nullable=False)
    arguments = db.relationship("ConstraintFunctionArgument", back_populates="function",
                                 cascade="all, delete-orphan", order_by="ConstraintFunctionArgument.position")

    def to_dict(self):
        return {"id_function": self.id_function, "code": self.code, "name": self.name,
                "result_type": self.result_type, "expression": self.expression_json,
                "arguments": [a.to_dict() for a in self.arguments]}


# аргумент функции value, minimum, maximum
class ConstraintFunctionArgument(db.Model):
    __tablename__ = "cfg_function_arguments"
    id = db.Column(db.Integer, primary_key=True)
    function_id = db.Column(db.Integer, db.ForeignKey("cfg_functions.id_function"), nullable=False)
    name = db.Column(db.String(60), nullable=False)
    data_type = db.Column(db.String(20), nullable=False)  # NUMBER/STRING/BOOLEAN/ANY
    position = db.Column(db.Integer, nullable=False)
    function = db.relationship("ConstraintFunction", back_populates="arguments")
    __table_args__ = (
        db.UniqueConstraint("function_id", "name", name="uq_function_arg_name"),
        db.UniqueConstraint("function_id", "position", name="uq_function_arg_position"),
    )

    def to_dict(self):
        return {"name": self.name, "data_type": self.data_type, "position": self.position}

#вызов функции
class FunctionCall(db.Model):
    __tablename__ = "cfg_function_calls"
    id_call = db.Column(db.Integer, primary_key=True)
    function_id = db.Column(db.Integer, db.ForeignKey("cfg_functions.id_function"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    function = db.relationship("ConstraintFunction")
    actual_arguments = db.relationship("FunctionActualArgument", back_populates="call",
                                       cascade="all, delete-orphan")

    def to_dict(self):
        return {"id_call": self.id_call, "function_id": self.function_id, "name": self.name,
                "actual_arguments": [a.to_dict() for a in self.actual_arguments]}

#фактический аргмуент вызова
class FunctionActualArgument(db.Model):
    __tablename__ = "cfg_function_actual_arguments"
    id = db.Column(db.Integer, primary_key=True)
    call_id = db.Column(db.Integer, db.ForeignKey("cfg_function_calls.id_call"), nullable=False)
    argument_name = db.Column(db.String(60), nullable=False)
    source_json = db.Column(db.Text, nullable=False)
    call = db.relationship("FunctionCall", back_populates="actual_arguments")
    __table_args__ = (
        db.UniqueConstraint("call_id", "argument_name", name="uq_call_actual_arg"),
    )

    def to_dict(self):
        import json
        return {"argument_name": self.argument_name, "source": json.loads(self.source_json)}


#ограничения для кокнретного шаблона
class ProductConstraint(db.Model):
    __tablename__ = "cfg_product_constraints"
    id_constraint = db.Column(db.Integer, primary_key=True)
    template_product_id = db.Column(db.Integer, db.ForeignKey("products.id_product"), nullable=False)
    call_id = db.Column(db.Integer, db.ForeignKey("cfg_function_calls.id_call"), nullable=False)
    description = db.Column(db.String(250), nullable=False)
    error_message = db.Column(db.String(500), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    call = db.relationship("FunctionCall")
    __table_args__ = (
        db.UniqueConstraint("template_product_id", "call_id", name="uq_template_constraint_call"),
    )

    def to_dict(self):
        return {"id_constraint": self.id_constraint, "template_product_id": self.template_product_id,
                "call": self.call.to_dict(), "description": self.description,
                "error_message": self.error_message, "is_active": self.is_active}


class CustomerOrder(db.Model):
    __tablename__ = "customer_orders"
    id_order = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String(40), nullable=False, unique=True)
    order_date = db.Column(db.Date, nullable=False, default=date.today)
    customer_id = db.Column(db.Integer, db.ForeignKey("organizations.id_organization"), nullable=False)
    supplier_id = db.Column(db.Integer, db.ForeignKey("organizations.id_organization"), nullable=False)
    contact_person = db.Column(db.String(120), nullable=False)
    contact_phone = db.Column(db.String(30))
    contact_email = db.Column(db.String(120))
    planned_delivery_date = db.Column(db.Date)
    delivery_address = db.Column(db.String(300))
    status = db.Column(db.String(20), nullable=False, default="DRAFT")
    total_cost = db.Column(db.Numeric(14, 2), nullable=False, default=0)
    comment = db.Column(db.Text)
    customer = db.relationship("Organization", foreign_keys=[customer_id])
    supplier = db.relationship("Organization", foreign_keys=[supplier_id])
    positions = db.relationship("OrderPosition", back_populates="order",
                                cascade="all, delete-orphan", order_by="OrderPosition.id_position")
    __table_args__ = (
        db.CheckConstraint("status IN ('DRAFT','SUBMITTED','IN_REVIEW','APPROVED','REJECTED')",
                           name="ck_order_status"),
    )

    def to_dict(self, include_positions=True):
        result = {"id_order": self.id_order, "order_number": self.order_number,
                  "order_date": self.order_date.isoformat(), "customer": self.customer.to_dict(),
                  "supplier": self.supplier.to_dict(), "contact_person": self.contact_person,
                  "contact_phone": self.contact_phone, "contact_email": self.contact_email,
                  "planned_delivery_date": self.planned_delivery_date.isoformat() if self.planned_delivery_date else None,
                  "delivery_address": self.delivery_address, "status": self.status,
                  "total_cost": float(self.total_cost or 0), "comment": self.comment}
        if include_positions:
            result["positions"] = [p.to_dict() for p in self.positions]
        return result


class OrderPosition(db.Model):
    __tablename__ = "order_positions"
    id_position = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("customer_orders.id_order"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id_product"), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Numeric(14, 2), nullable=False)
    total_price = db.Column(db.Numeric(14, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="DRAFT")
    comment = db.Column(db.Text)
    product = db.relationship("Product")
    order = db.relationship("CustomerOrder", back_populates="positions")
    __table_args__ = (
        db.CheckConstraint("quantity > 0", name="ck_order_position_quantity"),
        db.CheckConstraint("unit_price >= 0 AND total_price >= 0", name="ck_order_position_price"),
        db.CheckConstraint("status IN ('DRAFT','IN_REVIEW','APPROVED','REJECTED')",
                           name="ck_order_position_status"),
    )

    def to_dict(self):
        role = ProductConfigurationRole.query.filter_by(product_id=self.product_id).first()
        variant_values = []
        if role and role.role == "CONFIGURATION_VARIANT":
            variant_values = [v.to_dict() for v in VariantParameterValue.query.filter_by(
                variant_product_id=self.product_id).all()]
        return {"id_position": self.id_position, "order_id": self.order_id,
                "product_id": self.product_id, "product_name": self.product.name,
                "designation": self.product.designation, "configuration_role": role.role if role else "WITHOUT_CONFIGURATOR",
                "quantity": self.quantity, "unit_price": float(self.unit_price),
                "total_price": float(self.total_price), "status": self.status,
                "comment": self.comment, "configuration": variant_values}
