# tests.py
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from datetime import date
from types import SimpleNamespace
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient
from .models import (
    CapitalExpenditure,
    CalculatedStatement,
    DebtFinancing,
    DepreciationSchedule,
    ExitValuation,
    FinancialModel,
    MacroAssumptions,
    OperatingExpenses,
    ProjectInformation,
    RevenueProduct,
    Scenario,
    TaxAssumptions,
    WorkingCapital,
)
from .calculation_engine import (
    CalculationEngine,
    CalculationInputError,
    InvalidIndustryLibraryInputError,
)
from .serializers import DebtFinancingSerializer, ProjectInformationSerializer

User = get_user_model()


class ModelGenerationApiTestCase(TestCase):
    def test_create_returns_model_and_default_scenario_ids(self):
        user = User.objects.create_user(email='generation@test.com', password='password')
        client = APIClient()
        client.force_authenticate(user=user)

        response = client.post(
            '/api/models/',
            {'name': 'Generation contract test', 'project_type': 'manufacturing'},
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNotNone(response.data.get('id'))
        self.assertEqual(len(response.data.get('scenarios', [])), 1)
        self.assertEqual(response.data['scenarios'][0]['scenario_type'], 'base')
        self.assertIsNotNone(response.data['scenarios'][0].get('id'))

        scenario_id = response.data['scenarios'][0]['id']
        invalid_input_response = client.patch(
            f'/api/scenarios/{scenario_id}/',
            {'project_info': {'days_in_year': 367}},
            format='json',
        )
        self.assertEqual(invalid_input_response.status_code, 400, invalid_input_response.data)
        self.assertIn(
            'Days in year must be either 365 or 366.',
            str(invalid_input_response.data),
        )

        save_response = client.patch(
            f'/api/scenarios/{scenario_id}/',
            {
                'name': 'Base Case',
                'scenario_type': 'base',
                'model': response.data['id'],
            },
            format='json',
        )

        self.assertEqual(save_response.status_code, 200, save_response.data)
        self.assertEqual(save_response.data['id'], scenario_id)

    def test_scenario_save_persists_project_information(self):
        user = User.objects.create_user(email='project-info@test.com', password='password')
        client = APIClient()
        client.force_authenticate(user=user)
        model_response = client.post(
            '/api/models/',
            {'name': 'Project information save test', 'project_type': 'manufacturing'},
            format='json',
        )
        scenario_id = model_response.data['scenarios'][0]['id']
        model = FinancialModel.objects.get(pk=model_response.data['id'])
        model.last_calculated_at = timezone.now()
        model.save(update_fields=['last_calculated_at', 'updated_at'])
        CalculatedStatement.objects.create(
            scenario_id=scenario_id,
            statement_type='is',
            line_item='Revenue',
            values_by_period={'2027': '100'},
        )

        response = client.patch(
            f'/api/scenarios/{scenario_id}/',
            {
                'project_info': {
                    'project_name': 'Saved plant',
                    'industry_sector': 'Manufacturing',
                    'industry_sub_type': 'Fertilizer',
                    'project_type': 'Greenfield',
                    'project_commencement_date': '2026-01-01',
                    'construction_start_date': '2026-01-01',
                    'construction_duration_months': 12,
                    'construction_end_date': '2026-12-31',
                    'operations_start_date': '2027-01-01',
                    'operations_duration_years': 20,
                },
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['project_info']['project_name'], 'Saved plant')
        partial_response = client.patch(
            f'/api/scenarios/{scenario_id}/',
            {'project_info': {'project_name': 'Updated plant'}},
            format='json',
        )
        self.assertEqual(partial_response.status_code, 200, partial_response.data)
        self.assertEqual(partial_response.data['project_info']['project_name'], 'Updated plant')
        self.assertEqual(partial_response.data['project_info']['industry_sector'], 'Manufacturing')
        model.refresh_from_db()
        # BE-4: saving inputs retains the last good results and timestamp until a new run succeeds.
        self.assertIsNotNone(model.last_calculated_at)
        self.assertTrue(Scenario.objects.get(pk=scenario_id).calculated_statements.exists())
        detail_response = client.get(f'/api/scenarios/{scenario_id}/')
        self.assertTrue(detail_response.data['has_calculated_results'])

    def test_project_info_partial_patch_without_existing_record_returns_validation_error(self):
        user = User.objects.create_user(email='project-info-partial@test.com', password='password')
        client = APIClient()
        client.force_authenticate(user=user)
        model_response = client.post(
            '/api/models/',
            {'name': 'Incomplete project info test', 'project_type': 'manufacturing'},
            format='json',
        )
        scenario_id = model_response.data['scenarios'][0]['id']

        response = client.patch(
            f'/api/scenarios/{scenario_id}/',
            {'project_info': {'project_name': 'Only a name'}},
            format='json',
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('industry_sector', response.data)
        self.assertIn('construction_duration_months', response.data)
        scenario = Scenario.objects.get(pk=scenario_id)
        with self.assertRaises(ProjectInformation.DoesNotExist):
            _ = scenario.project_info

    def test_project_info_save_round_trips_for_all_ui_sectors(self):
        user = User.objects.create_user(email='all-sectors-save@test.com', password='password')
        client = APIClient()
        client.force_authenticate(user=user)
        sectors = (
            ('Mining and Natural Resources', 'Exploration'),
            ('Technology', 'SaaS'),
            ('Other', 'Custom'),
            ('Energy & Power', 'Solar'),
            ('Oil & Gas', 'Upstream (E&P)'),
            ('Infrastructure', 'Roads & Bridges'),
            ('Healthcare', 'Hospital'),
            ('Agriculture', 'Crop Farming'),
            ('Real Estate', 'Residential'),
            ('Manufacturing', 'Fertilizer'),
        )

        for index, (sector, sub_type) in enumerate(sectors):
            with self.subTest(sector=sector):
                model_response = client.post(
                    '/api/models/',
                    {'name': f'{sector} save test {index}', 'project_type': 'general'},
                    format='json',
                )
                self.assertEqual(model_response.status_code, 201, model_response.data)
                scenario_id = model_response.data['scenarios'][0]['id']
                payload = {
                    'project_info': {
                        'project_name': f'{sector} test project',
                        'industry_sector': sector,
                        'industry_sub_type': sub_type,
                        'project_type': 'Greenfield',
                        'project_commencement_date': '2026-01-01',
                        'construction_start_date': '2026-01-01',
                        'construction_duration_months': 24,
                        'construction_end_date': '2027-12-31',
                        'operations_start_date': '2028-01-01',
                        'operations_duration_years': 20,
                    }
                }
                save_response = client.patch(
                    f'/api/scenarios/{scenario_id}/',
                    payload,
                    format='json',
                )
                self.assertEqual(save_response.status_code, 200, save_response.data)
                reload_response = client.get(f'/api/scenarios/{scenario_id}/')
                self.assertEqual(reload_response.status_code, 200, reload_response.data)
                self.assertEqual(reload_response.data['project_info']['industry_sector'], sector)

    def test_debt_financing_rejects_incomplete_equity_and_debt_mix(self):
        serializer = DebtFinancingSerializer(data={
            'equity_percentage': '23.9',
            'debt_percentage': '43.0',
            'base_rate_value': '5.0',
            'interest_margin_spread': '3.5',
            'loan_tenor_years': 15,
            'upfront_fees_pct': '2.0',
            'commitment_fee_pct': '0.5',
        })

        self.assertFalse(serializer.is_valid())
        self.assertIn('debt_percentage', serializer.errors)
        self.assertIn('total 100%', str(serializer.errors))

    def test_excel_exports_require_calculated_outputs(self):
        user = User.objects.create_user(email='export-gate@test.com', password='password')
        client = APIClient()
        client.force_authenticate(user=user)
        model_response = client.post(
            '/api/models/',
            {'name': 'Export gate test', 'project_type': 'manufacturing'},
            format='json',
        )
        model_id = model_response.data['id']
        scenario_id = model_response.data['scenarios'][0]['id']

        scenario_export = client.get(f'/api/scenarios/{scenario_id}/export_excel/')
        scenario_pdf_export = client.get(f'/api/scenarios/{scenario_id}/export_pdf/')
        model_export = client.get(f'/api/models/{model_id}/export_excel/')
        model_pdf_export = client.get(f'/api/models/{model_id}/export_pdf/')

        self.assertEqual(scenario_export.status_code, 409, scenario_export.data)
        self.assertEqual(scenario_pdf_export.status_code, 409, scenario_pdf_export.data)
        self.assertEqual(model_export.status_code, 409, model_export.data)
        self.assertEqual(model_pdf_export.status_code, 409, model_pdf_export.data)

    def test_failed_model_calculation_does_not_mark_model_calculated(self):
        user = User.objects.create_user(email='failed-calculation@test.com', password='password')
        client = APIClient()
        client.force_authenticate(user=user)
        model_response = client.post(
            '/api/models/',
            {'name': 'Failed calculation test', 'project_type': 'manufacturing'},
            format='json',
        )

        response = client.post(f"/api/models/{model_response.data['id']}/calculate/", format='json')
        model = FinancialModel.objects.get(pk=model_response.data['id'])

        # BE-2: failed calculation returns HTTP 400 with explicit error text.
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(response.data['status'], 'error')
        self.assertIn('Complete the required model sections', response.data['message'])
        self.assertIsNone(model.last_calculated_at)
        self.assertIsNotNone(model.calculation_error)

    def test_project_information_api_rejects_invalid_calendar_assumptions(self):
        project_info = ProjectInformationSerializer()

        with self.assertRaisesRegex(ValidationError, "Days in year must be either 365 or 366"):
            project_info.validate_days_in_year(367)

        with self.assertRaisesRegex(ValidationError, "Hours in day must be between 1 and 24"):
            project_info.validate_hours_in_day(25)

        self.assertEqual(project_info.validate_days_in_year(366), 366)
        self.assertEqual(project_info.validate_hours_in_day(24), 24)

    def test_project_information_validation_without_initial_data_is_safe(self):
        serializer = ProjectInformationSerializer()

        self.assertEqual(serializer.validate({}), {})

    def test_fertilizer_frontend_payload_round_trip_and_failure_preserves_results(self):
        user = User.objects.create_user(email='fert-e2e@test.com', password='password')
        client = APIClient()
        client.force_authenticate(user=user)

        create_res = client.post(
            '/api/models/',
            {'name': 'Fertilizer E2E', 'project_type': 'manufacturing'},
            format='json',
        )
        self.assertEqual(create_res.status_code, 201, create_res.data)
        model_id = create_res.data['id']
        scenario_id = create_res.data['scenarios'][0]['id']

        payload = {
            'project_info': {
                'project_name': 'Fertilizer Plant E2E',
                'industry_sector': 'Manufacturing',
                'industry_sub_type': 'Fertilizer',
                'project_type': 'Greenfield',
                'project_commencement_date': '2025-01-01',
                'construction_start_date': '2025-01-01',
                'construction_duration_months': 60,
                'construction_end_date': '2029-12-31',
                'operations_start_date': '2030-01-01',
                'operations_duration_years': 10,
                'total_capacity': 1000,
                'capacity_unit': 'tonnes/year',
            },
            'macro_assumptions': {
                'reporting_currency': 'USD',
                'exchange_rate_local_per_usd': 1500,
                'base_year': 2025,
                'periodicity': 'Annually',
                'number_of_years': 12,
                'local_inflation_rate': 10,
                'foreign_inflation_rate': 2.5,
                'longterm_target_inflation': 9,
                'revenue_opex_escalation_usd': 2.5,
                'discount_rate_wacc': 10,
                'risk_free_rate': 4,
                'benchmark_rate_value': 5,
                'terminal_growth_rate': 2,
                'contingency_buffer': 5,
            },
            'revenue_products': [
                {
                    'product_order': 1,
                    'product_name': 'Urea',
                    'unit_of_measure': 'tonnes',
                    'year_1_sales_volume': 100000,
                    'unit_price_year_1': 500,
                    'volume_growth_rate': 0,
                    'price_escalation_rate': 2,
                    'seasonality_pattern': 'Quarterly Peaks',
                }
            ],
            'operating_expenses': {
                'variable_cost_pct_revenue': 25,
                'total_headcount': 50,
                'average_annual_salary': 20000,
                'salary_escalation_rate': 2,
                'benefits_payroll_tax_pct': 10,
                'power_electricity_cost_annual': 500000,
                'water_gas_utilities_annual': 200000,
                'utilities_escalation_rate': 2,
                'regular_maintenance_pct_revenue': 2,
                'insurance_annual': 100000,
                'marketing_sales_pct_revenue': 1,
                'administrative_expenses_annual': 200000,
                'rent_facilities_annual': 0,
                'technology_software_annual': 50000,
                'professional_fees_annual': 50000,
                'payables_days_dpo': 30,
            },
            'capital_expenditure': {
                'land_cost': 10000000,
                'construction_building_cost': 20000000,
                'equipment_machinery_cost': 60000000,
                'ffe_cost': 10000000,
                'vehicles_it_equipment': 2000000,
                'project_contingency': 1000000,
                'pre_operating_expenses': 500000,
                'initial_working_capital': 3000000,
                'contingency_pct': 0,
                'professional_fees_pct': 0,
                'permits_approvals_pct': 0,
                'vat_on_construction_pct': 0,
                'construction_loan_interest_rate': 8,
                'construction_drawdown_schedule': [20, 20, 20, 20, 20],
                'replacement_capex_pct_revenue': 0,
                'expansion_capex': 0,
            },
            'debt_financing': {
                'equity_percentage': 40,
                'debt_percentage': 60,
                'offplan_presales_percentage': None,
                'interest_rate_type': 'Floating',
                'base_rate_type': 'MPR',
                'base_rate_value': 5,
                'interest_margin_spread': 3,
                'loan_tenor_years': 8,
                'grace_period_months': 12,
                'repayment_type': 'Amortising (Equal Installments)',
                'dsra_requirement_months': 3,
                'dsra_funding_source': 'Cash',
                'upfront_fees_pct': 1.5,
                'commitment_fee_pct': 0.25,
            },
            'tax_assumptions': {
                'corporate_income_tax_rate': 30,
                'tax_holiday_years': 5,
                'tax_holiday_rate': 5,
                'education_tax_pct': 3,
                'tax_loss_carryforward_years': 7,
                'vat_sales_tax_rate': 7.5,
                'wht_dividends': 10,
                'wht_interest': 10,
                'wht_services': 5,
                'wht_rent': 10,
                'initial_allowance_pct': 20,
                'annual_allowance_pct': 15,
            },
            'working_capital': {
                'initial_wc_pct_year1_opex': 30,
                'receivables_days_dso': 30,
                'inventory_days_dio': 30,
                'payables_days_dpo': 30,
                'wc_pct_revenue': 0,
                'minimum_cash_balance': 100000,
            },
            'depreciation_schedules': [
                {'asset_category': 'land', 'depreciation_method': 'straight_line', 'asset_value': 10000000, 'useful_life_years': 0, 'residual_value_pct': 100},
                {'asset_category': 'buildings', 'depreciation_method': 'straight_line', 'asset_value': 20000000, 'useful_life_years': 40, 'residual_value_pct': 10},
                {'asset_category': 'equipment', 'depreciation_method': 'straight_line', 'asset_value': 60000000, 'useful_life_years': 15, 'residual_value_pct': 5},
                {'asset_category': 'ffe', 'depreciation_method': 'straight_line', 'asset_value': 10000000, 'useful_life_years': 7, 'residual_value_pct': 0},
            ],
            'exit_valuation': {
                'exit_year': 10,
                'exit_multiple_ev_ebitda': 6,
                'terminal_growth_rate_pct': 2,
                'discount_rate_npv_pct': 10,
                'target_irr_pct': 15,
                'target_equity_irr_pct': 15,
                'target_project_irr_pct': 15,
                'payback_period_target_years': 5,
                'minimum_moic': 1.5,
                'transaction_costs_pct': 3,
                'valuation_method': 'Multiple-based',
            },
        }

        save_res = client.patch(f'/api/scenarios/{scenario_id}/', payload, format='json')
        self.assertEqual(save_res.status_code, 200, save_res.data)

        # Round-trip checks for FE-2, FE-3, FE-4, FE-5, FE-8, FE-16, BE-7
        detail = client.get(f'/api/scenarios/{scenario_id}/').data
        self.assertEqual(detail['debt_financing']['base_rate_type'], 'MPR')
        self.assertEqual(detail['debt_financing']['loan_tenor_years'], 8)
        self.assertEqual(detail['debt_financing']['grace_period_months'], 12)
        self.assertEqual(detail['tax_assumptions']['tax_holiday_years'], 5)
        self.assertEqual(float(detail['tax_assumptions']['tax_holiday_rate']), 5.0)
        self.assertEqual(float(detail['capital_expenditure']['initial_working_capital']), 3000000.0)
        self.assertEqual(float(detail['capital_expenditure']['vehicles_it_equipment']), 2000000.0)
        self.assertEqual(float(detail['capital_expenditure']['project_contingency']), 1000000.0)
        self.assertEqual(float(detail['capital_expenditure']['pre_operating_expenses']), 500000.0)
        self.assertEqual(float(detail['tax_assumptions']['education_tax_pct']), 3.0)
        self.assertEqual(float(detail['tax_assumptions']['initial_allowance_pct']), 20.0)
        self.assertEqual(float(detail['capital_expenditure']['replacement_capex_pct_revenue']), 0.0)
        self.assertEqual(float(detail['capital_expenditure']['construction_loan_interest_rate']), 8.0)
        self.assertEqual(detail['capital_expenditure']['construction_drawdown_schedule'], [20.0, 20.0, 20.0, 20.0, 20.0])
        self.assertEqual(float(detail['operating_expenses']['variable_cost_pct_revenue']), 25.0)
        self.assertEqual(float(detail['working_capital']['initial_wc_pct_year1_opex']), 30.0)
        self.assertEqual(detail['revenue_products'][0]['seasonality_pattern'], 'Quarterly Peaks')

        calc_res = client.post(f'/api/models/{model_id}/calculate/', format='json')
        self.assertEqual(calc_res.status_code, 200, calc_res.data)
        self.assertEqual(calc_res.data['status'], 'success')

        model = FinancialModel.objects.get(pk=model_id)
        last_good_ts = model.last_calculated_at
        self.assertIsNotNone(last_good_ts)

        # BE-7 PATCH edge case: updating legacy year_1/2/3 without dynamic list clears stale schedule
        patch_legacy = client.patch(
            f'/api/scenarios/{scenario_id}/',
            {'capital_expenditure': {'year_1_drawdown_pct': 50, 'year_2_drawdown_pct': 50, 'year_3_drawdown_pct': 0}},
            format='json',
        )
        self.assertEqual(patch_legacy.status_code, 200, patch_legacy.data)
        self.assertEqual(patch_legacy.data['capital_expenditure']['construction_drawdown_schedule'], [])

        # BE-2 / BE-4 / BE-5: break drawdown total, save (keeps old results), recalculate -> 400 + log + keeps timestamp
        client.patch(
            f'/api/scenarios/{scenario_id}/',
            {'capital_expenditure': {'year_1_drawdown_pct': 10, 'year_2_drawdown_pct': 10, 'year_3_drawdown_pct': 0}},
            format='json',
        )
        self.assertTrue(Scenario.objects.get(pk=scenario_id).calculated_statements.exists())

        fail_res = client.post(f'/api/models/{model_id}/calculate/', format='json')
        self.assertEqual(fail_res.status_code, 400, fail_res.data)
        self.assertEqual(fail_res.data['status'], 'error')
        self.assertIn('100%', fail_res.data['message'])

        model.refresh_from_db()
        self.assertEqual(model.last_calculated_at, last_good_ts)
        self.assertTrue(Scenario.objects.get(pk=scenario_id).calculated_statements.exists())
        latest_log = Scenario.objects.get(pk=scenario_id).calculation_logs.order_by('-started_at').first()
        self.assertIsNotNone(latest_log)
        self.assertEqual(latest_log.status, 'failed')


class P2FixesTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='p2@test.com', password='password')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.model = FinancialModel.objects.create(
            name='P2 Model',
            owner=self.user,
            project_type='manufacturing',
        )

    def test_be20_excel_import_is_disabled(self):
        res = self.client.post('/api/models/import_as_calculated_model/', {'filename': 'test.xlsx', 'sheets': [{}]}, format='json')
        self.assertEqual(res.status_code, 501, res.data)

    def test_be21_scenario_calculate_rejects_get(self):
        scenario = Scenario.objects.create(model=self.model, name='Base', scenario_type='base')
        res = self.client.get(f'/api/scenarios/{scenario.id}/calculate/')
        self.assertEqual(res.status_code, 405, res.data)

    def test_be22_multiple_custom_scenarios_allowed(self):
        s1 = Scenario.objects.create(model=self.model, name='Custom 1', scenario_type='custom')
        s2 = Scenario.objects.create(model=self.model, name='Custom 2', scenario_type='custom')
        self.assertNotEqual(s1.id, s2.id)

    def test_be16_irr_handles_multiple_sign_changes(self):
        engine = CalculationEngine()
        # Cash flow with 2 sign changes: -100, +230, -132 => IRR roots at 10% and 20%
        irr = engine._calculate_irr([-100.0, 230.0, -132.0])
        self.assertIsNotNone(irr)
        self.assertAlmostEqual(irr, 0.10, places=3)

    def test_be18_exit_year_accepts_calendar_year(self):
        engine = CalculationEngine()
        macro = SimpleNamespace(base_year=2025, number_of_years=10)
        self.assertEqual(engine._resolve_exit_year_index(SimpleNamespace(exit_year=2029), macro), 4)
        self.assertEqual(engine._resolve_exit_year_index(SimpleNamespace(exit_year=5), macro), 4)

    def test_be19_discount_rate_override_updates_valuation_and_macro(self):
        scenario = Scenario.objects.create(model=self.model, name='Base', scenario_type='base')
        MacroAssumptions.objects.create(
            scenario=scenario,
            exchange_rate_local_per_usd=1,
            base_year=2025,
            periodicity='Annually',
            number_of_years=5,
            local_inflation_rate=2,
            foreign_inflation_rate=2,
            longterm_target_inflation=2,
            revenue_opex_escalation_usd=2,
            discount_rate_wacc=10,
            risk_free_rate=4,
            benchmark_rate_value=5,
            terminal_growth_rate=2,
            contingency_buffer=0,
        )
        ExitValuation.objects.create(
            scenario=scenario,
            exit_year=5,
            exit_multiple_ev_ebitda=6,
            terminal_growth_rate_pct=2,
            discount_rate_npv_pct=12,
            target_irr_pct=15,
            target_equity_irr_pct=15,
            target_project_irr_pct=15,
            payback_period_target_years=5,
            minimum_moic=1.5,
            transaction_costs_pct=3,
            valuation_method='Multiple-based',
        )
        engine = CalculationEngine()
        engine.scenario = scenario
        engine._prepare_scenario({'discount_rate_adj': 2})
        self.assertEqual(float(engine.macro.discount_rate_wacc), 12.0)
        self.assertEqual(float(engine.valuation.discount_rate_npv_pct), 14.0)


class CalculationEngineTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='test@test.com', password='password')
        self.model = FinancialModel.objects.create(
            name='Test Model',
            owner=self.user,
            project_type='manufacturing'
        )
        self.scenario = Scenario.objects.create(
            model=self.model,
            name='Base Case',
            scenario_type='base'
        )
    
    def test_calculation_engine(self):
        engine = CalculationEngine()
        with self.assertRaisesRegex(CalculationInputError, "Complete the required model sections"):
            engine.calculate_scenario(self.scenario, user=self.user)

    def test_populated_annual_project_calculates_balanced_statements(self):
        ProjectInformation.objects.create(
            scenario=self.scenario,
            project_name="Test Plant",
            industry_sector="Manufacturing",
            industry_sub_type="General",
            project_type="Greenfield",
            project_commencement_date=date(2025, 1, 1),
            construction_start_date=date(2025, 1, 1),
            construction_duration_months=12,
            construction_end_date=date(2025, 12, 31),
            operations_start_date=date(2026, 1, 1),
            operations_duration_years=20,
            total_capacity=100,
            capacity_unit="tonnes/year",
        )
        MacroAssumptions.objects.create(
            scenario=self.scenario,
            exchange_rate_local_per_usd=1,
            base_year=2025,
            periodicity="Annually",
            number_of_years=5,
            local_inflation_rate=2,
            foreign_inflation_rate=2,
            longterm_target_inflation=2,
            revenue_opex_escalation_usd=2,
            discount_rate_wacc=10,
            risk_free_rate=4,
            benchmark_rate_value=5,
            terminal_growth_rate=2,
            contingency_buffer=5,
        )
        RevenueProduct.objects.create(
            scenario=self.scenario,
            product_name="Finished goods",
            unit_of_measure="tonnes",
            year_1_sales_volume=10000,
            unit_price_year_1=200,
            volume_growth_rate=2,
            price_escalation_rate=2,
        )
        OperatingExpenses.objects.create(
            scenario=self.scenario,
            total_headcount=10,
            average_annual_salary=30000,
            salary_escalation_rate=2,
            benefits_payroll_tax_pct=20,
            power_electricity_cost_annual=50000,
            water_gas_utilities_annual=10000,
            utilities_escalation_rate=2,
            regular_maintenance_pct_revenue=2,
            insurance_annual=10000,
            marketing_sales_pct_revenue=1,
            administrative_expenses_annual=20000,
            rent_facilities_annual=0,
            technology_software_annual=5000,
            professional_fees_annual=5000,
            payables_days_dpo=30,
        )
        CapitalExpenditure.objects.create(
            scenario=self.scenario,
            land_cost=100000,
            construction_building_cost=500000,
            equipment_machinery_cost=300000,
            ffe_cost=100000,
            contingency_pct=5,
            professional_fees_pct=2,
            permits_approvals_pct=1,
            vat_on_construction_pct=0,
            year_1_drawdown_pct=100,
            year_2_drawdown_pct=0,
            year_3_drawdown_pct=0,
            replacement_capex_pct_revenue=1,
        )
        DebtFinancing.objects.create(
            scenario=self.scenario,
            equity_percentage=50,
            debt_percentage=50,
            base_rate_value=5,
            interest_margin_spread=3,
            loan_tenor_years=5,
            upfront_fees_pct=1,
            commitment_fee_pct=0.5,
        )
        TaxAssumptions.objects.create(
            scenario=self.scenario,
            corporate_income_tax_rate=25,
            vat_sales_tax_rate=0,
            wht_dividends=0,
            wht_interest=0,
            initial_allowance_pct=0,
            annual_allowance_pct=0,
        )
        WorkingCapital.objects.create(
            scenario=self.scenario,
            initial_wc_pct_year1_opex=0,
            receivables_days_dso=30,
            inventory_days_dio=15,
            payables_days_dpo=30,
            wc_pct_revenue=0,
            minimum_cash_balance=10000,
        )
        DepreciationSchedule.objects.create(
            scenario=self.scenario,
            asset_category="equipment",
            asset_value=1000000,
            useful_life_years=20,
            residual_value_pct=0,
        )
        ExitValuation.objects.create(
            scenario=self.scenario,
            exit_year=5,
            exit_multiple_ev_ebitda=6,
            terminal_growth_rate_pct=2,
            discount_rate_npv_pct=10,
            target_irr_pct=15,
            target_equity_irr_pct=15,
            target_project_irr_pct=15,
            payback_period_target_years=5,
            minimum_moic=1.5,
            transaction_costs_pct=3,
            valuation_method="Multiple-based",
        )

        project_info = self.scenario.project_info
        debt_financing = self.scenario.debt_financing
        debt_financing.offplan_presales_percentage = 10
        debt_financing.save(update_fields=["offplan_presales_percentage"])
        with self.assertRaisesRegex(CalculationInputError, "off-plan pre-sales cannot be used"):
            CalculationEngine().calculate_scenario(self.scenario, user=self.user, save_results=False)
        debt_financing.offplan_presales_percentage = 0
        debt_financing.save(update_fields=["offplan_presales_percentage"])

        project_info.days_in_year = 367
        project_info.save(update_fields=["days_in_year"])
        with self.assertRaisesRegex(CalculationInputError, "Days in year must be either 365 or 366"):
            CalculationEngine().calculate_scenario(self.scenario, user=self.user, save_results=False)
        project_info.days_in_year = 366
        project_info.hours_in_day = 25
        project_info.save(update_fields=["days_in_year", "hours_in_day"])
        with self.assertRaisesRegex(CalculationInputError, "Hours in day must be between 1 and 24"):
            CalculationEngine().calculate_scenario(self.scenario, user=self.user, save_results=False)
        project_info.hours_in_day = 24
        project_info.save(update_fields=["hours_in_day"])

        # BE-7: drawdown schedule extending past construction period must be rejected
        capex = self.scenario.capital_expenditure
        capex.construction_drawdown_schedule = [20, 20, 20, 20, 20]
        capex.save(update_fields=["construction_drawdown_schedule"])
        with self.assertRaisesRegex(CalculationInputError, "exceeds the 1-year construction period"):
            CalculationEngine().calculate_scenario(self.scenario, user=self.user, save_results=False)
        capex.construction_drawdown_schedule = []
        capex.save(update_fields=["construction_drawdown_schedule"])

        result = CalculationEngine().calculate_scenario(
            self.scenario,
            user=self.user,
            save_results=True,
        )
        self.assertEqual(result["status"], "success")
        balance_checks = CalculatedStatement.objects.get(
            scenario=self.scenario,
            statement_type="bs",
            line_item="Balance Check (should be 0)",
        ).values_by_period
        self.assertTrue(
            all(abs(value) <= 0.02 for value in balance_checks.values()),
            balance_checks,
        )
        valuation = CalculatedStatement.objects.get(
            scenario=self.scenario,
            statement_type="valuation",
        ).values_by_period
        self.assertGreater(valuation["Terminal Value"], 0)
        self.assertIsNotNone(valuation["Equity MOIC (x)"])
        self.assertIsNotNone(valuation["Equity IRR (%)"])
        capitalized_interest = CalculatedStatement.objects.get(
            scenario=self.scenario,
            statement_type="debt",
            line_item="Capitalized Interest",
        ).values_by_period
        self.assertGreater(capitalized_interest["2025"], 0)
        upfront_fees = CalculatedStatement.objects.get(
            scenario=self.scenario,
            statement_type="debt",
            line_item="Upfront Fees",
        ).values_by_period
        self.assertGreater(upfront_fees["2025"], 0)
        commitment_fees = CalculatedStatement.objects.get(
            scenario=self.scenario,
            statement_type="debt",
            line_item="Commitment Fees",
        ).values_by_period
        self.assertGreater(commitment_fees["2025"], 0)
        dsra = CalculatedStatement.objects.get(
            scenario=self.scenario,
            statement_type="dividend",
            line_item="DSRA Closing Balance",
        ).values_by_period
        self.assertGreater(dsra["2029"], 0)

    def test_industry_library_values_round_trip_through_project_information(self):
        library_inputs = {
            "Energy & Power:Solar:project": {
                "p50Yield": "1250",
                "sourceTier": "Tier 4: Market and user data",
                "sourceReference": "Project energy-yield assessment",
            }
        }
        serializer = ProjectInformationSerializer(data={
            "project_name": "Solar Test",
            "project_location": "Test",
            "industry_sector": "Energy & Power",
            "industry_sub_type": "Solar",
            "industry_library_inputs": library_inputs,
            "industry_library_metadata": {"itemCode": "SOL"},
            "industry_library_schema": {
                "project": [{"id": "p50Yield", "type": "number"}]
            },
            "project_type": "Greenfield",
            "project_commencement_date": "2026-01-01",
            "construction_start_date": "2026-02-01",
            "construction_duration_months": 12,
            "construction_end_date": "2027-01-31",
            "operations_start_date": "2027-02-01",
            "operations_duration_years": 20,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        project_info = serializer.save(scenario=self.scenario)
        project_info.refresh_from_db()
        serialized = ProjectInformationSerializer(project_info).data
        self.assertEqual(serialized["industry_library_inputs"], library_inputs)
        self.assertEqual(serialized["industry_library_metadata"]["itemCode"], "SOL")
        self.assertEqual(serialized["industry_library_schema"]["project"][0]["id"], "p50Yield")

    def test_library_numeric_values_require_a_source_record(self):
        serializer = ProjectInformationSerializer(data={
            "industry_sector": "Energy & Power",
            "industry_sub_type": "Solar",
            "industry_library_inputs": {
                "Energy & Power:Solar:project": {"p50Yield": "1250"}
            },
            "industry_library_schema": {
                "project": [{"id": "p50Yield", "type": "number"}]
            },
        })
        with self.assertRaises(ValidationError):
            serializer.validate({
                "industry_sector": "Energy & Power",
                "industry_sub_type": "Solar",
                "industry_library_inputs": {
                    "Energy & Power:Solar:project": {"p50Yield": "1250"}
                },
                "industry_library_schema": {
                    "project": [{"id": "p50Yield", "type": "number"}]
                },
            })

    def test_solar_p50_yield_supplies_missing_mwh_revenue_volume(self):
        engine = CalculationEngine()
        engine.periods = ["2026"]
        engine.project_info = SimpleNamespace(
            industry_sector="Energy & Power",
            industry_sub_type="Solar",
            operations_start_date=date(2026, 1, 1),
            operations_duration_years=20,
            industry_library_inputs={
                "Energy & Power:Solar:project": {"p50Yield": 1250}
            },
        )
        engine.revenue_products = [
            SimpleNamespace(
                year_1_sales_volume=0,
                unit_price_year_1=50,
                volume_growth_rate=0,
                price_escalation_rate=0,
                unit_of_measure="MWh",
                product_name="Solar generation",
                number_of_units=None,
                sale_price_per_unit=None,
                revenue_rampup_months=None,
                seasonal_adjustment_factor=1,
                sales_absorption_period_months=None,
            )
        ]
        revenue = engine._calculate_revenue()
        self.assertEqual(revenue["Solar generation"]["2026"], 62500)

    def test_solar_p50_yield_overrides_manual_revenue_volume(self):
        engine = CalculationEngine()
        engine.periods = ["2026"]
        engine.project_info = SimpleNamespace(
            industry_sector="Energy & Power",
            industry_sub_type="Solar",
            operations_start_date=date(2026, 1, 1),
            operations_duration_years=20,
            industry_library_inputs={
                "Energy & Power:Solar:project": {"p50Yield": 1250}
            },
        )
        engine.revenue_products = [
            SimpleNamespace(
                year_1_sales_volume=1000,
                unit_price_year_1=50,
                volume_growth_rate=0,
                price_escalation_rate=0,
                unit_of_measure="MWh",
                product_name="Solar generation",
                number_of_units=None,
                sale_price_per_unit=None,
                revenue_rampup_months=None,
                seasonal_adjustment_factor=1,
                sales_absorption_period_months=None,
            )
        ]
        revenue = engine._calculate_revenue()
        self.assertEqual(revenue["Solar generation"]["2026"], 62500)

    def test_invalid_solar_p50_value_is_not_converted_to_zero_revenue(self):
        engine = CalculationEngine()
        engine.periods = ["2026"]
        engine.project_info = SimpleNamespace(
            industry_sector="Energy & Power",
            industry_sub_type="Solar",
            operations_start_date=date(2026, 1, 1),
            operations_duration_years=20,
            industry_library_inputs={
                "Energy & Power:Solar:project": {"p50Yield": "not-a-number"}
            },
        )
        engine.revenue_products = [
            SimpleNamespace(
                year_1_sales_volume=0,
                unit_price_year_1=50,
                volume_growth_rate=0,
                price_escalation_rate=0,
                unit_of_measure="MWh",
                product_name="Solar generation",
                number_of_units=None,
                sale_price_per_unit=None,
                revenue_rampup_months=None,
                seasonal_adjustment_factor=1,
                sales_absorption_period_months=None,
            )
        ]
        with self.assertRaises(InvalidIndustryLibraryInputError):
            engine._calculate_revenue()

    def test_irr_uses_bounded_root_for_conventional_cash_flows(self):
        engine = CalculationEngine()
        irr = engine._calculate_irr([-100.0, 60.0, 60.0])
        self.assertIsNotNone(irr)
        self.assertAlmostEqual(irr, 0.130662386, places=6)

    def test_irr_is_not_reported_without_a_unique_root(self):
        engine = CalculationEngine()
        self.assertIsNone(engine._calculate_irr([100.0, 50.0, 25.0]))
        self.assertIsNone(engine._calculate_irr([-100.0, -50.0, -25.0]))
        # BE-16: multi-sign-change series now resolves to the closest real root (10%)
        irr = engine._calculate_irr([-100.0, 230.0, -132.0])
        self.assertIsNotNone(irr)
        self.assertAlmostEqual(irr, 0.10, places=3)

    def test_npv_discounts_first_forecast_period_by_one_year(self):
        engine = CalculationEngine()
        self.assertAlmostEqual(
            engine._calculate_npv([110.0], 0.1),
            100.0,
            places=6,
        )

    def test_property_sales_follow_absorption_period_and_stop_at_inventory_limit(self):
        engine = CalculationEngine()
        engine.periods = ["2026", "2027", "2028"]
        engine.project_info = SimpleNamespace(
            industry_sector="Real Estate",
            industry_sub_type="Residential",
            operations_start_date=date(2026, 1, 1),
            operations_duration_years=20,
            industry_library_inputs={},
        )
        engine.revenue_products = [
            SimpleNamespace(
                year_1_sales_volume=0,
                unit_price_year_1=0,
                volume_growth_rate=0,
                price_escalation_rate=0,
                unit_of_measure="unit",
                product_name="Apartments",
                number_of_units=12,
                sale_price_per_unit=100000,
                revenue_rampup_months=None,
                seasonal_adjustment_factor=1,
                sales_absorption_period_months=24,
            )
        ]

        revenue = engine._calculate_revenue()["Apartments"]
        self.assertEqual(revenue, {"2026": 600000, "2027": 600000, "2028": 0})

    def test_partial_first_operating_year_applies_ramp_up(self):
        engine = CalculationEngine()
        engine.periods = ["2026", "2027"]
        engine.project_info = SimpleNamespace(
            industry_sector="Manufacturing",
            industry_sub_type="General",
            operations_start_date=date(2026, 7, 1),
            operations_duration_years=20,
            industry_library_inputs={},
        )
        engine.revenue_products = [
            SimpleNamespace(
                year_1_sales_volume=1200,
                unit_price_year_1=1,
                volume_growth_rate=0,
                price_escalation_rate=0,
                unit_of_measure="units",
                product_name="Production",
                number_of_units=None,
                sale_price_per_unit=None,
                revenue_rampup_months=6,
                seasonal_adjustment_factor=1,
                sales_absorption_period_months=None,
            )
        ]

        revenue = engine._calculate_revenue()["Production"]
        self.assertGreater(revenue["2026"], 300)
        self.assertLess(revenue["2026"], 310)
        self.assertEqual(revenue["2027"], 1200)

    def test_p1_fixes_null_presales_run_log_repayment_and_dynamic_drawdown(self):
        # BE-5: validation failure must still create a failed CalculationLog entry.
        with self.assertRaises(CalculationInputError):
            CalculationEngine().calculate_scenario(self.scenario, user=self.user, save_results=True)
        failed_log = self.scenario.calculation_logs.order_by("-started_at").first()
        self.assertIsNotNone(failed_log)
        self.assertEqual(failed_log.status, "failed")
        self.assertIn("Complete the required model sections", failed_log.error_message)

        # Populate a fertilizer Manufacturing project with 5-year drawdown, null pre-sales,
        # pioneer tax holiday, education tax, and Straight Line / Amortising repayment.
        ProjectInformation.objects.create(
            scenario=self.scenario,
            project_name="Fertilizer Plant",
            industry_sector="Manufacturing",
            industry_sub_type="Fertilizer",
            project_type="Greenfield",
            project_commencement_date=date(2025, 1, 1),
            construction_start_date=date(2025, 1, 1),
            construction_duration_months=60,
            construction_end_date=date(2029, 12, 31),
            operations_start_date=date(2030, 1, 1),
            operations_duration_years=10,
            total_capacity=1000,
            capacity_unit="tonnes/year",
        )
        MacroAssumptions.objects.create(
            scenario=self.scenario,
            exchange_rate_local_per_usd=1500,
            base_year=2025,
            periodicity="Annually",
            number_of_years=12,
            local_inflation_rate=10,
            foreign_inflation_rate=2.5,
            longterm_target_inflation=9,
            revenue_opex_escalation_usd=2.5,
            discount_rate_wacc=10,
            risk_free_rate=4,
            benchmark_rate_value=5,
            terminal_growth_rate=2,
            contingency_buffer=5,
        )
        RevenueProduct.objects.create(
            scenario=self.scenario,
            product_name="Urea",
            unit_of_measure="tonnes",
            year_1_sales_volume=100000,
            unit_price_year_1=500,
            volume_growth_rate=0,
            price_escalation_rate=2,
        )
        OperatingExpenses.objects.create(
            scenario=self.scenario,
            variable_cost_pct_revenue=25,
            total_headcount=50,
            average_annual_salary=20000,
            salary_escalation_rate=2,
            benefits_payroll_tax_pct=10,
            power_electricity_cost_annual=500000,
            water_gas_utilities_annual=200000,
            utilities_escalation_rate=2,
            regular_maintenance_pct_revenue=2,
            insurance_annual=100000,
            marketing_sales_pct_revenue=1,
            administrative_expenses_annual=200000,
            rent_facilities_annual=0,
            technology_software_annual=50000,
            professional_fees_annual=50000,
            payables_days_dpo=30,
        )
        CapitalExpenditure.objects.create(
            scenario=self.scenario,
            land_cost=10000000,
            construction_building_cost=20000000,
            equipment_machinery_cost=60000000,
            ffe_cost=10000000,
            contingency_pct=0,
            professional_fees_pct=0,
            permits_approvals_pct=0,
            vat_on_construction_pct=0,
            construction_drawdown_schedule=[20, 20, 20, 20, 20],
            replacement_capex_pct_revenue=0,
        )
        debt = DebtFinancing.objects.create(
            scenario=self.scenario,
            equity_percentage=40,
            debt_percentage=60,
            offplan_presales_percentage=None,  # BE-1
            base_rate_value=5,
            interest_margin_spread=3,
            loan_tenor_years=8,
            grace_period_months=12,
            repayment_type="Amortising (Equal Installments)",  # BE-6
            upfront_fees_pct=1,
            commitment_fee_pct=0.5,
        )
        TaxAssumptions.objects.create(
            scenario=self.scenario,
            corporate_income_tax_rate=30,
            tax_holiday_years=5,
            education_tax_pct=3,
            vat_sales_tax_rate=7.5,
            wht_dividends=10,
            wht_interest=10,
            initial_allowance_pct=25,
            annual_allowance_pct=20,
        )
        WorkingCapital.objects.create(
            scenario=self.scenario,
            initial_wc_pct_year1_opex=10,
            receivables_days_dso=30,
            inventory_days_dio=30,
            payables_days_dpo=30,
            wc_pct_revenue=0,
            minimum_cash_balance=100000,
        )
        DepreciationSchedule.objects.create(
            scenario=self.scenario,
            asset_category="equipment",
            asset_value=60000000,
            useful_life_years=15,
            residual_value_pct=5,
        )
        ExitValuation.objects.create(
            scenario=self.scenario,
            exit_year=10,
            exit_multiple_ev_ebitda=6,
            terminal_growth_rate_pct=2,
            discount_rate_npv_pct=10,
            target_irr_pct=15,
            target_equity_irr_pct=15,
            target_project_irr_pct=15,
            payback_period_target_years=5,
            minimum_moic=1.5,
            transaction_costs_pct=3,
            valuation_method="Multiple-based",
        )

        res = CalculationEngine().calculate_scenario(self.scenario, user=self.user, save_results=True)
        self.assertEqual(res["status"], "success")

        # BE-7: check debt draws happen in all 5 construction years (2025..2029)
        debt_draws = CalculatedStatement.objects.get(
            scenario=self.scenario, statement_type="debt", line_item="Drawdowns"
        ).values_by_period
        for yr in ("2025", "2026", "2027", "2028", "2029"):
            self.assertGreater(debt_draws[yr], 0)

        # FE-7 / non-zero depreciation check
        dep = CalculatedStatement.objects.get(
            scenario=self.scenario, statement_type="is", line_item="Depreciation"
        ).values_by_period
        self.assertGreater(dep["2030"], 0)
        # Tax holiday respected (first 5 operating years 2030-2034 = 0 corporate tax)
        corp_tax = CalculatedStatement.objects.get(
            scenario=self.scenario, statement_type="is", line_item="Corporate Tax"
        ).values_by_period
        self.assertEqual(corp_tax["2030"], 0)
        # Variable operating cost (25% raw material) applied
        total_opex = CalculatedStatement.objects.get(
            scenario=self.scenario, statement_type="is", line_item="Total Operating Expenses"
        ).values_by_period
        self.assertGreater(total_opex["2030"], 10000000)

        # BE-6: Straight Line repayment also calculates cleanly
        debt.repayment_type = "Straight Line"
        debt.save(update_fields=["repayment_type"])
        res_sl = CalculationEngine().calculate_scenario(self.scenario, user=self.user, save_results=False)
        self.assertEqual(res_sl["status"], "success")