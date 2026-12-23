"""
Enhanced Django Serializers for Financial Modeling Application
Supports complete input/output serialization for 170+ variables
"""

from rest_framework import serializers
from decimal import Decimal, InvalidOperation
from datetime import date
from django.db import transaction
import math
from .models import (
    FinancialModel, Scenario, ProjectInformation, MacroAssumptions,
    RevenueProduct, OperatingExpenses, CapitalExpenditure, DebtFinancing,
    TaxAssumptions, WorkingCapital, DepreciationSchedule, DividendPolicy,
    ExitValuation, CalculatedStatement, ModelTemplate, CalculationLog,
    ChatSession, ChatMessage
)


# ============================================================================
# INPUT SERIALIZERS - Matching enhanced-input-model-page.tsx structure
# ============================================================================

class ProjectInformationSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectInformation
        exclude = ['id', 'scenario']

    def validate_days_in_year(self, value):
        if value not in (365, 366):
            raise serializers.ValidationError("Days in year must be either 365 or 366.")
        return value

    def validate_hours_in_day(self, value):
        if value < 1 or value > 24:
            raise serializers.ValidationError("Hours in day must be between 1 and 24.")
        return value

    def validate_industry_library_inputs(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Industry library inputs must be an object keyed by industry scope.")
        if len(value) > 100:
            raise serializers.ValidationError("Industry library inputs cannot contain more than 100 scopes.")
        for scope, fields in value.items():
            if not isinstance(scope, str) or not isinstance(fields, dict):
                raise serializers.ValidationError("Each industry scope must contain an object of field values.")
            if len(fields) > 500:
                raise serializers.ValidationError(f"Scope '{scope}' cannot contain more than 500 fields.")
            for field_id, field_value in fields.items():
                if not isinstance(field_id, str) or not isinstance(field_value, (str, int, float, bool, type(None))):
                    raise serializers.ValidationError(
                        "Industry library values must be scalar strings, numbers, booleans, or null."
                    )
                if isinstance(field_value, float) and not math.isfinite(field_value):
                    raise serializers.ValidationError("Industry library numeric values must be finite.")
        return value

    def validate_industry_library_metadata(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Industry library metadata must be an object.")
        return value

    def validate_industry_library_schema(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Industry library schema must be an object.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance
        industry = attrs.get(
            "industry_sector",
            instance.industry_sector if instance is not None else "",
        )
        sub_type = attrs.get(
            "industry_sub_type",
            instance.industry_sub_type if instance is not None else "",
        )
        scope_prefix = f"{industry}:{sub_type}:"
        inputs = attrs.get(
            "industry_library_inputs",
            instance.industry_library_inputs if instance is not None else {},
        )
        schema = attrs.get(
            "industry_library_schema",
            instance.industry_library_schema if instance is not None else {},
        )

        if not isinstance(inputs, dict) or not isinstance(schema, dict):
            return attrs

        source_fields = {"sourceTier", "sourceReference", "sourceDate", "licence"}
        for scope, values in inputs.items():
            if not scope.startswith(scope_prefix) or not isinstance(values, dict):
                continue
            domain = scope[len(scope_prefix):]
            definitions = schema.get(domain, [])
            definitions_by_id = {
                field.get("id"): field
                for field in definitions
                if isinstance(field, dict) and isinstance(field.get("id"), str)
            } if isinstance(definitions, list) else {}
            numeric_values = []
            for field_id, value in values.items():
                if field_id in source_fields or value in (None, ""):
                    continue
                definition = definitions_by_id.get(field_id)
                if not definition:
                    continue
                if definition.get("type") == "number":
                    try:
                        number = Decimal(str(value))
                    except (InvalidOperation, ValueError, TypeError) as exc:
                        raise serializers.ValidationError(
                            {f"industry_library_inputs.{scope}.{field_id}": "Enter a valid numeric value."}
                        ) from exc
                    if not number.is_finite():
                        raise serializers.ValidationError(
                            {f"industry_library_inputs.{scope}.{field_id}": "Value must be finite."}
                        )
                    bounds = definition.get("validation", {})
                    if not isinstance(bounds, dict):
                        raise serializers.ValidationError(
                            {f"industry_library_schema.{domain}.{field_id}.validation": "Validation rules must be an object."}
                        )
                    if "minimum" in bounds and number < Decimal(str(bounds["minimum"])):
                        raise serializers.ValidationError(
                            {f"industry_library_inputs.{scope}.{field_id}": f"Value must be at least {bounds['minimum']}."}
                        )
                    if "maximum" in bounds and number > Decimal(str(bounds["maximum"])):
                        raise serializers.ValidationError(
                            {f"industry_library_inputs.{scope}.{field_id}": f"Value must be at most {bounds['maximum']}."}
                        )
                    numeric_values.append(field_id)
                elif definition.get("type") == "select" and value not in definition.get("options", []):
                    raise serializers.ValidationError(
                        {f"industry_library_inputs.{scope}.{field_id}": "Select a value from the supplied options."}
                    )

            if numeric_values:
                tier = str(values.get("sourceTier", ""))
                reference = str(values.get("sourceReference", "")).strip()
                allowed_tiers = {
                    "Tier 1: Official and primary",
                    "Tier 2: Institutional and industry",
                    "Tier 3: Commercial data",
                    "Tier 4: Market and user data",
                }
                if tier not in allowed_tiers or not reference:
                    raise serializers.ValidationError(
                        {f"industry_library_inputs.{scope}": "Numeric library inputs require a source tier and source/reference or project-override rationale."}
                    )
                if tier.startswith(("Tier 1", "Tier 2", "Tier 3")):
                    source_date = str(values.get("sourceDate", "")).strip()
                    licence = str(values.get("licence", "")).strip()
                    try:
                        date.fromisoformat(source_date)
                    except ValueError as exc:
                        raise serializers.ValidationError(
                            {f"industry_library_inputs.{scope}": "Tier 1–3 values require a valid YYYY-MM-DD source date."}
                        ) from exc
                    if not licence:
                        raise serializers.ValidationError(
                            {f"industry_library_inputs.{scope}": "Tier 1–3 values require a licence / usage-rights record."}
                        )
        return attrs


class MacroAssumptionsSerializer(serializers.ModelSerializer):
    class Meta:
        model = MacroAssumptions
        exclude = ['id', 'scenario']


class RevenueProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = RevenueProduct
        exclude = ['id', 'scenario']
        
    def validate_product_order(self, value):
        if value < 1 or value > 10:
            raise serializers.ValidationError("Product order must be between 1 and 10")
        return value


class OperatingExpensesSerializer(serializers.ModelSerializer):
    total_staff_cost_calculated = serializers.SerializerMethodField()
    
    class Meta:
        model = OperatingExpenses
        exclude = ['id', 'scenario']
    
    def get_total_staff_cost_calculated(self, obj):
        """Calculate: Headcount × Avg Salary × (1 + Benefits%)"""
        base_cost = Decimal(obj.total_headcount) * obj.average_annual_salary
        with_benefits = base_cost * (1 + obj.benefits_payroll_tax_pct / 100)
        return float(with_benefits)


class CapitalExpenditureSerializer(serializers.ModelSerializer):
    total_hard_costs = serializers.SerializerMethodField()
    total_capex = serializers.SerializerMethodField()
    interest_during_construction = serializers.SerializerMethodField()
    total_development_cost = serializers.SerializerMethodField()
    
    class Meta:
        model = CapitalExpenditure
        exclude = ['id', 'scenario']
    
    def get_total_hard_costs(self, obj):
        """Calculate sum of all hard costs"""
        hard_costs = (
            obj.land_cost + 
            obj.construction_building_cost + 
            obj.equipment_machinery_cost + 
            obj.ffe_cost
        )
        if obj.vehicles_it_equipment:
            hard_costs += obj.vehicles_it_equipment
        # Add real estate specific costs if present
        if obj.carpark_cost:
            hard_costs += obj.carpark_cost
        if obj.amenities_cost:
            hard_costs += obj.amenities_cost
        if obj.apartment_construction_cost:
            hard_costs += obj.apartment_construction_cost
        if obj.hotel_commercial_cost:
            hard_costs += obj.hotel_commercial_cost
        
        return float(hard_costs)
    
    def get_total_capex(self, obj):
        """Calculate total CAPEX including soft costs"""
        hard_costs = Decimal(str(self.get_total_hard_costs(obj)))
        
        contingency = hard_costs * obj.contingency_pct / 100
        prof_fees = hard_costs * obj.professional_fees_pct / 100
        permits = hard_costs * obj.permits_approvals_pct / 100
        vat = hard_costs * obj.vat_on_construction_pct / 100
        fixed_soft_costs = (
            (obj.project_contingency or Decimal("0"))
            + (obj.pre_operating_expenses or Decimal("0"))
        )
        
        total = hard_costs + contingency + prof_fees + permits + vat + fixed_soft_costs
        return float(total)
    
    def get_interest_during_construction(self, obj):
        """Estimate IDC based on construction loan rate and duration"""
        if (
            not obj.capitalize_interest
            or obj.construction_loan_interest_rate in (None, 0)
        ):
            return 0
        
        # Simplified IDC calculation
        # Assumes average debt balance of 50% of total capex over construction period
        total_capex = Decimal(str(self.get_total_capex(obj)))
        
        # Get construction duration from project info (if available)
        try:
            construction_months = obj.scenario.project_info.construction_duration_months
        except ProjectInformation.DoesNotExist:
            return None
        construction_years = Decimal(construction_months) / 12
        
        avg_balance = total_capex * Decimal('0.5')
        idc = avg_balance * obj.construction_loan_interest_rate / 100 * construction_years
        
        return float(idc)
    
    def get_total_development_cost(self, obj):
        """Total CAPEX + IDC"""
        total_capex = Decimal(str(self.get_total_capex(obj)))
        interest = self.get_interest_during_construction(obj)
        if interest is None:
            return None
        idc = Decimal(str(interest))
        return float(total_capex + idc)

    def validate_construction_drawdown_schedule(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("Construction drawdown schedule must be a list of percentages.")
        normalized = []
        for idx, item in enumerate(value, start=1):
            try:
                pct = Decimal(str(item))
            except Exception:
                raise serializers.ValidationError(f"Drawdown year {idx} must be a number.")
            if pct < 0:
                raise serializers.ValidationError(f"Drawdown year {idx} cannot be negative.")
            normalized.append(float(pct))
        return normalized

    def validate(self, attrs):
        attrs = super().validate(attrs)
        schedule = attrs.get("construction_drawdown_schedule")
        if schedule:
            for i, field_name in enumerate(("year_1_drawdown_pct", "year_2_drawdown_pct", "year_3_drawdown_pct")):
                if field_name not in attrs:
                    attrs[field_name] = Decimal(str(schedule[i])) if i < len(schedule) else Decimal("0")
        elif (
            "construction_drawdown_schedule" not in attrs
            and any(k in attrs for k in ("year_1_drawdown_pct", "year_2_drawdown_pct", "year_3_drawdown_pct"))
            and self.instance is not None
            and self.instance.construction_drawdown_schedule
        ):
            # Avoid letting a stale dynamic list override newly patched legacy year_1/2/3 fields.
            attrs["construction_drawdown_schedule"] = []
        return attrs


class DebtFinancingSerializer(serializers.ModelSerializer):
    all_in_interest_rate = serializers.SerializerMethodField()
    equity_amount = serializers.SerializerMethodField()
    debt_amount = serializers.SerializerMethodField()
    total_project_cost = serializers.SerializerMethodField()
    
    class Meta:
        model = DebtFinancing
        exclude = ['id', 'scenario']
    
    def get_all_in_interest_rate(self, obj):
        """Base rate + spread"""
        return float(obj.base_rate_value + obj.interest_margin_spread)
    
    def get_total_project_cost(self, obj):
        """Return the CAPEX basis used by the calculation engine for funding amounts."""
        try:
            capex = obj.scenario.capital_expenditure
        except CapitalExpenditure.DoesNotExist:
            return None
        return CapitalExpenditureSerializer(capex).get_total_capex(capex)
    
    def get_equity_amount(self, obj):
        """Calculate equity amount from percentage"""
        project_cost = self.get_total_project_cost(obj)
        if project_cost is None:
            return None
        total_cost = Decimal(str(project_cost))
        return float(total_cost * obj.equity_percentage / 100)
    
    def get_debt_amount(self, obj):
        """Calculate debt amount from percentage"""
        project_cost = self.get_total_project_cost(obj)
        if project_cost is None:
            return None
        total_cost = Decimal(str(project_cost))
        return float(total_cost * obj.debt_percentage / 100)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance
        equity = attrs.get(
            "equity_percentage",
            instance.equity_percentage if instance is not None else None,
        )
        debt = attrs.get(
            "debt_percentage",
            instance.debt_percentage if instance is not None else None,
        )
        if equity is not None and debt is not None:
            if equity < 0 or debt < 0:
                raise serializers.ValidationError(
                    {"equity_percentage": "Funding percentages cannot be negative."}
                )
            if equity + debt != Decimal("100"):
                raise serializers.ValidationError({
                    "debt_percentage": "Equity and debt percentages must total 100%."
                })

        presales = attrs.get(
            "offplan_presales_percentage",
            instance.offplan_presales_percentage if instance is not None else None,
        )
        if presales is not None and not Decimal("0") <= presales <= Decimal("100"):
            raise serializers.ValidationError({
                "offplan_presales_percentage": "Pre-sales percentage must be between 0% and 100%."
            })
        return attrs


class TaxAssumptionsSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaxAssumptions
        exclude = ['id', 'scenario']


class WorkingCapitalSerializer(serializers.ModelSerializer):
    cash_cycle_days = serializers.SerializerMethodField()
    
    class Meta:
        model = WorkingCapital
        exclude = ['id', 'scenario']
    
    def get_cash_cycle_days(self, obj):
        """DSO + DIO - DPO"""
        return obj.receivables_days_dso + obj.inventory_days_dio - obj.payables_days_dpo


class DepreciationScheduleSerializer(serializers.ModelSerializer):
    class Meta:
        model = DepreciationSchedule
        exclude = ['id', 'scenario']


class DividendPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = DividendPolicy
        exclude = ['id', 'scenario']


class ExitValuationSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExitValuation
        exclude = ['id', 'scenario']


# ============================================================================
# SCENARIO SERIALIZER - Complete with all inputs
# ============================================================================

class ScenarioDetailSerializer(serializers.ModelSerializer):
    """
    Complete scenario with all input categories
    Used for GET requests to retrieve all data
    """
    has_calculated_results = serializers.SerializerMethodField()
    project_info = ProjectInformationSerializer(required=False)
    model_id = serializers.IntegerField(source='model.id', read_only=True)
    macro_assumptions = MacroAssumptionsSerializer(required=False)
    revenue_products = RevenueProductSerializer(many=True, required=False)
    operating_expenses = OperatingExpensesSerializer(required=False)
    capital_expenditure = CapitalExpenditureSerializer(required=False)
    debt_financing = DebtFinancingSerializer(required=False)
    tax_assumptions = TaxAssumptionsSerializer(required=False)
    working_capital = WorkingCapitalSerializer(required=False)
    depreciation_schedules = DepreciationScheduleSerializer(many=True, required=False)
    dividend_policy = DividendPolicySerializer(required=False)
    exit_valuation = ExitValuationSerializer(required=False)
    
    class Meta:
        model = Scenario
        fields = [
            'id', 'model_id', 'name', 'scenario_type', 'is_active', 'created_at',
            'has_calculated_results',
            'project_info', 'macro_assumptions', 'revenue_products',
            'operating_expenses', 'capital_expenditure', 'debt_financing',
            'tax_assumptions', 'working_capital', 'depreciation_schedules',
            'dividend_policy', 'exit_valuation'
        ]

    def get_has_calculated_results(self, obj):
        return obj.calculated_statements.exists()


class ScenarioCreateUpdateSerializer(serializers.ModelSerializer):
    """
    Writable scenario serializer for POST/PUT/PATCH
    Accepts nested input data
    """
    project_info = ProjectInformationSerializer(required=False)
    macro_assumptions = MacroAssumptionsSerializer(required=False)
    revenue_products = RevenueProductSerializer(many=True, required=False)
    operating_expenses = OperatingExpensesSerializer(required=False)
    capital_expenditure = CapitalExpenditureSerializer(required=False)
    debt_financing = DebtFinancingSerializer(required=False)
    tax_assumptions = TaxAssumptionsSerializer(required=False)
    working_capital = WorkingCapitalSerializer(required=False)
    depreciation_schedules = DepreciationScheduleSerializer(many=True, required=False)
    dividend_policy = DividendPolicySerializer(required=False)
    exit_valuation = ExitValuationSerializer(required=False)
    
    class Meta:
        model = Scenario
        fields = [
            'id', 'model', 'name', 'scenario_type', 'is_active',
            'project_info', 'macro_assumptions', 'revenue_products',
            'operating_expenses', 'capital_expenditure', 'debt_financing',
            'tax_assumptions', 'working_capital', 'depreciation_schedules',
            'dividend_policy', 'exit_valuation'
        ]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        debt_data = attrs.get("debt_financing", {})
        presales = debt_data.get("offplan_presales_percentage")
        if presales is None and self.instance is not None and "debt_financing" not in attrs:
            try:
                presales = self.instance.debt_financing.offplan_presales_percentage
            except DebtFinancing.DoesNotExist:
                pass

        project_info_data = attrs.get("project_info", {})
        sector = project_info_data.get("industry_sector")
        if sector is None and self.instance is not None:
            try:
                sector = self.instance.project_info.industry_sector
            except ProjectInformation.DoesNotExist:
                sector = None

        if presales not in (None, Decimal("0")) and sector != "Real Estate":
            raise serializers.ValidationError({
                "debt_financing": {
                    "offplan_presales_percentage": "Off-plan pre-sales are only supported for Real Estate projects."
                }
            })
        return attrs
    
    @transaction.atomic
    def create(self, validated_data):
        """Handle nested creation of all input categories"""
        # Extract nested data
        project_info_data = validated_data.pop('project_info', None)
        macro_data = validated_data.pop('macro_assumptions', None)
        revenue_products_data = validated_data.pop('revenue_products', [])
        opex_data = validated_data.pop('operating_expenses', None)
        capex_data = validated_data.pop('capital_expenditure', None)
        debt_data = validated_data.pop('debt_financing', None)
        tax_data = validated_data.pop('tax_assumptions', None)
        wc_data = validated_data.pop('working_capital', None)
        depreciation_data = validated_data.pop('depreciation_schedules', [])
        dividend_data = validated_data.pop('dividend_policy', None)
        valuation_data = validated_data.pop('exit_valuation', None)
        
        # Create scenario
        scenario = Scenario.objects.create(**validated_data)
        
        # Create nested objects
        if project_info_data:
            ProjectInformation.objects.create(scenario=scenario, **project_info_data)
        
        if macro_data:
            MacroAssumptions.objects.create(scenario=scenario, **macro_data)
        
        for product_data in revenue_products_data:
            RevenueProduct.objects.create(scenario=scenario, **product_data)
        
        if opex_data:
            OperatingExpenses.objects.create(scenario=scenario, **opex_data)
        
        if capex_data:
            CapitalExpenditure.objects.create(scenario=scenario, **capex_data)
        
        if debt_data:
            DebtFinancing.objects.create(scenario=scenario, **debt_data)
        
        if tax_data:
            TaxAssumptions.objects.create(scenario=scenario, **tax_data)
        
        if wc_data:
            WorkingCapital.objects.create(scenario=scenario, **wc_data)
        
        for dep_data in depreciation_data:
            DepreciationSchedule.objects.create(scenario=scenario, **dep_data)
        
        if dividend_data:
            DividendPolicy.objects.create(scenario=scenario, **dividend_data)
        
        if valuation_data:
            ExitValuation.objects.create(scenario=scenario, **valuation_data)
        
        return scenario
    
    @transaction.atomic
    def update(self, instance, validated_data):
        """Handle nested updates"""
        input_fields = {
            'project_info', 'macro_assumptions', 'revenue_products',
            'operating_expenses', 'capital_expenditure', 'debt_financing',
            'tax_assumptions', 'working_capital', 'depreciation_schedules',
            'dividend_policy', 'exit_valuation',
        }
        inputs_changed = bool(input_fields.intersection(validated_data))

        # Update nested OneToOne fields
        one_to_one_fields = {
            'project_info': (ProjectInformation, ProjectInformationSerializer),
            'macro_assumptions': (MacroAssumptions, MacroAssumptionsSerializer),
            'operating_expenses': (OperatingExpenses, OperatingExpensesSerializer),
            'capital_expenditure': (CapitalExpenditure, CapitalExpenditureSerializer),
            'debt_financing': (DebtFinancing, DebtFinancingSerializer),
            'tax_assumptions': (TaxAssumptions, TaxAssumptionsSerializer),
            'working_capital': (WorkingCapital, WorkingCapitalSerializer),
            'dividend_policy': (DividendPolicy, DividendPolicySerializer),
            'exit_valuation': (ExitValuation, ExitValuationSerializer),
        }
        
        for field_name, (model_class, serializer_class) in one_to_one_fields.items():
            if field_name in validated_data:
                nested_data = validated_data.pop(field_name)
                try:
                    nested_instance = getattr(instance, field_name)
                    # Update existing
                    if (
                        field_name == 'capital_expenditure'
                        and 'construction_drawdown_schedule' not in nested_data
                        and any(k in nested_data for k in ('year_1_drawdown_pct', 'year_2_drawdown_pct', 'year_3_drawdown_pct'))
                        and nested_instance.construction_drawdown_schedule
                    ):
                        nested_instance.construction_drawdown_schedule = []
                    for attr, value in nested_data.items():
                        setattr(nested_instance, attr, value)
                    nested_instance.save()
                except model_class.DoesNotExist:
                    nested_serializer = serializer_class(
                        data=nested_data,
                        context=self.context,
                    )
                    nested_serializer.is_valid(raise_exception=True)
                    nested_serializer.save(scenario=instance)
        
        # Handle many-to-many like fields (revenue_products, depreciation_schedules)
        if 'revenue_products' in validated_data:
            products_data = validated_data.pop('revenue_products')
            # Delete existing and recreate (simpler than complex update logic)
            instance.revenue_products.all().delete()
            for product_data in products_data:
                RevenueProduct.objects.create(scenario=instance, **product_data)
        
        if 'depreciation_schedules' in validated_data:
            dep_data = validated_data.pop('depreciation_schedules')
            instance.depreciation_schedules.all().delete()
            for schedule_data in dep_data:
                DepreciationSchedule.objects.create(scenario=instance, **schedule_data)
        
        # Update scenario fields
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        
        # Input changes do not erase the last good results. Successful recalculation
        # replaces results in _save_results; failed recalculation keeps this snapshot.

        return instance


# ============================================================================
# FINANCIAL MODEL SERIALIZERS
# ============================================================================

class ScenarioListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for scenario list"""
    model_name = serializers.CharField(source='model.name', read_only=True)
    model_id = serializers.IntegerField(source='model.id', read_only=True)
    
    class Meta:
        model = Scenario
        fields = ['id', 'name', 'scenario_type', 'is_active', 'created_at', 'model_name', 'model_id']


class FinancialModelListSerializer(serializers.ModelSerializer):
    """List view of financial models"""
    project_type_display = serializers.CharField(source='get_project_type_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    
    class Meta:
        model = FinancialModel
        fields = [
            'id', 'name', 'project_type', 'project_type_display',
            'status', 'status_display', 'completion_percentage',
            'created_at', 'updated_at', 'last_calculated_at'
        ]


class FinancialModelDetailSerializer(serializers.ModelSerializer):
    """Detail view with scenarios"""
    scenarios = ScenarioListSerializer(many=True, read_only=True)
    project_type_display = serializers.CharField(source='get_project_type_display', read_only=True)
    
    class Meta:
        model = FinancialModel
        fields = [
            'id', 'name', 'project_type', 'project_type_display', 'status',
            'created_at', 'updated_at', 'last_calculated_at',
            'completion_percentage', 'is_calculation_in_progress',
            'calculation_error', 'scenarios'
        ]


class FinancialModelCreateSerializer(serializers.ModelSerializer):
    """Create new financial model"""
    class Meta:
        model = FinancialModel
        fields = ['name', 'project_type']
    
    def create(self, validated_data):
        # Set owner from request context
        validated_data['owner'] = self.context['request'].user
        model = FinancialModel.objects.create(**validated_data)
        
        # Auto-create Base Case scenario
        Scenario.objects.create(
            model=model,
            name='Base Case',
            scenario_type='base'
        )
        
        return model

    def to_representation(self, instance):
        return FinancialModelDetailSerializer(instance, context=self.context).data



# ============================================================================
# OUTPUT SERIALIZERS - Calculated Results
# ============================================================================

class CalculatedStatementSerializer(serializers.ModelSerializer):
    statement_type_display = serializers.CharField(source='get_statement_type_display', read_only=True)
    
    class Meta:
        model = CalculatedStatement
        fields = [
            'id', 'statement_type', 'statement_type_display',
            'line_item', 'values_by_period', 'calculated_at'
        ]


# ============================================================================
# TEMPLATE SERIALIZERS
# ============================================================================

class ModelTemplateSerializer(serializers.ModelSerializer):
    """For saving and loading templates"""
    created_by_name = serializers.CharField(source='created_by.username', read_only=True)
    
    class Meta:
        model = ModelTemplate
        fields = [
            'id', 'name', 'description', 'project_type',
            'is_public', 'template_data', 'created_by', 'created_by_name',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_by', 'created_at', 'updated_at']


class TemplateCreateFromScenarioSerializer(serializers.Serializer):
    """
    Serializer for creating a template from an existing scenario
    """
    name = serializers.CharField(max_length=255)
    description = serializers.CharField(required=False, allow_blank=True)
    is_public = serializers.BooleanField(default=False)
    scenario_id = serializers.IntegerField()
    project_type = serializers.CharField(max_length=50, required=False)
    
    def validate_scenario_id(self, value):
        """Ensure scenario exists and user has access"""
        user = self.context['request'].user
        try:
            scenario = Scenario.objects.get(id=value, model__owner=user)
            return value
        except Scenario.DoesNotExist:
            raise serializers.ValidationError("Scenario not found or access denied")
    
    def create(self, validated_data):
        """Create template from scenario data"""
        user = self.context['request'].user
        scenario_id = validated_data['scenario_id']
        scenario = Scenario.objects.get(id=scenario_id)
        
        # Serialize all scenario data
        scenario_serializer = ScenarioDetailSerializer(scenario)
        template_data = scenario_serializer.data
        
        # Create template
        template = ModelTemplate.objects.create(
            name=validated_data['name'],
            description=validated_data.get('description', ''),
            project_type=validated_data.get('project_type') or scenario.model.project_type,
            created_by=user,
            is_public=validated_data.get('is_public', False),
            template_data=template_data
        )
        
        return template


# ============================================================================
# CALCULATION LOG SERIALIZER
# ============================================================================

class CalculationLogSerializer(serializers.ModelSerializer):
    triggered_by_name = serializers.CharField(source='triggered_by.username', read_only=True)
    
    class Meta:
        model = CalculationLog
        fields = [
            'id', 'status', 'started_at', 'completed_at',
            'duration_seconds', 'error_message', 'triggered_by_name'
        ]

# ============================================================================
# CHAT SERIALIZERS
# ============================================================================

class ChatMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatMessage
        fields = ['id', 'role', 'content', 'timestamp']


class ChatSessionListSerializer(serializers.ModelSerializer):
    """Summarized view for the sidebar"""
    class Meta:
        model = ChatSession
        fields = ['id', 'title', 'financial_model', 'created_at', 'updated_at']


class ChatSessionDetailSerializer(serializers.ModelSerializer):
    """Detailed view including all messages"""
    messages = ChatMessageSerializer(many=True, read_only=True)

    class Meta:
        model = ChatSession
        fields = ['id', 'title', 'financial_model', 'created_at', 'updated_at', 'messages']