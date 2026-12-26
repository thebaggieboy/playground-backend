"""
Enhanced Django Views for Financial Modeling Application
Implements calculation engine, Excel export, template management
"""

from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.pagination import PageNumberPagination
from django.http import FileResponse, HttpResponse
from django.db import transaction, models
from django.utils import timezone
from datetime import datetime
import io
import json
import math
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


# ============================================================================
# PAGINATION
# ============================================================================

class StandardResultsPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100

from .models import (
    FinancialModel, Scenario, CalculatedStatement, ModelTemplate, CalculationLog,
    ChatSession, ChatMessage
)
from .serializers import (
    FinancialModelListSerializer, FinancialModelDetailSerializer,
    FinancialModelCreateSerializer, ScenarioListSerializer,
    ScenarioDetailSerializer, ScenarioCreateUpdateSerializer,
    CalculatedStatementSerializer, ModelTemplateSerializer,
    TemplateCreateFromScenarioSerializer, CalculationLogSerializer,
    ChatSessionListSerializer, ChatSessionDetailSerializer, ChatMessageSerializer
)


# ============================================================================
# FINANCIAL MODEL VIEWSET
# ============================================================================

class FinancialModelViewSet(viewsets.ModelViewSet):
    """
    Handles CRUD for Financial Models
    """
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsPagination  # #12
    
    def get_queryset(self):
        return FinancialModel.objects.filter(owner=self.request.user).prefetch_related('scenarios')
    
    def get_serializer_class(self):
        if self.action == 'create':
            return FinancialModelCreateSerializer
        elif self.action == 'list':
            return FinancialModelListSerializer
        return FinancialModelDetailSerializer

    @action(detail=False, methods=['get'], url_path='oanda-rate')
    def oanda_rate(self, request):
        """Return a USD conversion rate using OANDA_ACCESS_TOKEN and OANDA_ACCOUNT_ID."""
        quote = request.query_params.get('quote', 'NGN').upper()
        if quote not in {'USD', 'NGN', 'EUR'}:
            return Response({'detail': 'Supported reporting currencies are USD, NGN, and EUR.'}, status=status.HTTP_400_BAD_REQUEST)

        if quote == 'USD':
            return Response({'base': 'USD', 'quote': 'USD', 'rate': 1, 'source': 'OANDA'})

        access_token = os.getenv('OANDA_ACCESS_TOKEN')
        account_id = os.getenv('OANDA_ACCOUNT_ID')
        if not access_token or not account_id:
            return Response({'detail': 'OANDA is not configured. Enter the exchange rate manually.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        environment = os.getenv('OANDA_ENVIRONMENT', 'practice').lower()
        host = 'https://api-fxtrade.oanda.com' if environment == 'live' else 'https://api-fxpractice.oanda.com'
        instrument = 'USD_NGN' if quote == 'NGN' else 'EUR_USD'
        query = urlencode({'instruments': instrument})
        url = f'{host}/v3/accounts/{account_id}/pricing?{query}'
        oanda_request = Request(url, headers={
            'Authorization': f'Bearer {access_token}',
            'Accept': 'application/json',
        })

        try:
            with urlopen(oanda_request, timeout=10) as response:
                payload = json.loads(response.read().decode('utf-8'))
        except HTTPError as error:
            message = 'OANDA rejected the configured credentials.' if error.code == 401 else 'OANDA could not provide this currency pair.'
            return Response({'detail': message}, status=status.HTTP_502_BAD_GATEWAY)
        except (URLError, TimeoutError):
            return Response({'detail': 'Could not connect to OANDA. Enter the exchange rate manually.'}, status=status.HTTP_502_BAD_GATEWAY)
        except (ValueError, KeyError):
            return Response({'detail': 'OANDA returned an invalid exchange rate.'}, status=status.HTTP_502_BAD_GATEWAY)

        prices = payload.get('prices', [])
        if not prices or not prices[0].get('bids') or not prices[0].get('asks'):
            return Response({'detail': 'OANDA returned no usable price for this currency pair.'}, status=status.HTTP_502_BAD_GATEWAY)

        try:
            bid = float(prices[0]['bids'][0]['price'])
            ask = float(prices[0]['asks'][0]['price'])
            midpoint = (bid + ask) / 2
            if not math.isfinite(midpoint) or midpoint <= 0:
                raise ValueError('Invalid OANDA midpoint')
            rate = 1 / midpoint if quote == 'EUR' else midpoint
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            return Response({'detail': 'OANDA returned an invalid exchange rate.'}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({
            'base': 'USD',
            'quote': quote,
            'rate': rate,
            'source': 'OANDA',
            'as_of': prices[0].get('time'),
        })
    
    @action(detail=True, methods=['post'])
    def calculate(self, request, pk=None):
        """
        Trigger model calculation for all scenarios
        POST /api/models/{id}/calculate/
        """
        model = self.get_object()
        
        # Prevent concurrent calculations
        if model.is_calculation_in_progress:
            return Response(
                {'error': 'Calculation already in progress'},
                status=status.HTTP_409_CONFLICT
            )
        
        try:
            # Mark calculation as in progress
            model.is_calculation_in_progress = True
            model.save()
            
            # Run calculation for all active scenarios — capture per-scenario failures (#11)
            from .calculation_engine import CalculationEngine
            engine = CalculationEngine()
            
            results = {}
            failed_steps = []

            for scenario in model.scenarios.filter(is_active=True):
                try:
                    result = engine.calculate_scenario(scenario, user=request.user)
                    results[scenario.name] = result
                except Exception as scenario_err:
                    failed_steps.append(scenario.name)
                    results[scenario.name] = {'error': str(scenario_err)}
            
            # Update model status (keep last_calculated_at intact if any scenario failed)
            model.is_calculation_in_progress = False
            if not failed_steps:
                model.last_calculated_at = timezone.now()
            model.calculation_error = ', '.join(failed_steps) if failed_steps else None
            model.save()
            
            if failed_steps:
                error_text = '; '.join(
                    f"{name}: {results[name].get('error', 'Unknown calculation error')}"
                    for name in failed_steps
                )
                return Response({
                    'status': 'error',
                    'message': error_text,
                    'results': results,
                    'failed_steps': failed_steps,
                }, status=status.HTTP_400_BAD_REQUEST)

            return Response({
                'status': 'success',
                'message': 'Model calculated successfully',
                'results': results,
                'failed_steps': [],
            }, status=status.HTTP_200_OK)
            
        except Exception as e:
            model.is_calculation_in_progress = False
            model.calculation_error = str(e)
            model.save()
            
            return Response({
                'status': 'error',
                'message': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=True, methods=['post'])
    def save_as_template(self, request, pk=None):
        """
        Save current model as a reusable template
        POST /api/models/{id}/save_as_template/
        Body: { "name": "Template Name", "description": "...", "is_public": false }
        """
        model = self.get_object()
        
        # Get base case scenario
        try:
            base_scenario = model.scenarios.get(scenario_type='base')
        except Scenario.DoesNotExist:
            return Response(
                {'error': 'Base case scenario not found'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Use project name as template name if not provided
        template_name = request.data.get('name', f"{model.name} Template")
        description = request.data.get('description', f"Template created from {model.name}")
        is_public = request.data.get('is_public', False)
        
        serializer = TemplateCreateFromScenarioSerializer(
            data={
                'name': template_name,
                'description': description,
                'is_public': is_public,
                'scenario_id': base_scenario.id
            },
            context={'request': request}
        )
        
        if serializer.is_valid():
            template = serializer.save()
            return Response(
                ModelTemplateSerializer(template).data,
                status=status.HTTP_201_CREATED
            )
        
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=True, methods=['get'])
    def export_excel(self, request, pk=None):
        """
        Export model to Excel with all scenarios
        GET /api/models/{id}/export_excel/
        """
        model = self.get_object()
        scenarios = model.scenarios.all()
        if not scenarios.exists() or scenarios.filter(calculated_statements__isnull=True).exists():
            return Response(
                {'detail': 'Run a successful calculation for every scenario before exporting.'},
                status=status.HTTP_409_CONFLICT
            )
        
        try:
            from .excel_export import ExcelExporter
            exporter = ExcelExporter()
            
            # Generate Excel file
            excel_buffer = exporter.export_model(model)
            
            # Create response
            response = HttpResponse(
                excel_buffer.getvalue(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            )
            response['Content-Disposition'] = f'attachment; filename="{model.name}.xlsx"'
            
            return response
            
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=True, methods=['get'])
    def export_pdf(self, request, pk=None):
        """
        Export model to PDF (uses base case scenario)
        GET /api/models/{id}/export_pdf/
        """
        model = self.get_object()
        
        try:
            # Use the base case scenario, fallback to first active
            scenario = (
                model.scenarios.filter(scenario_type='base').first() or
                model.scenarios.filter(is_active=True).first() or
                model.scenarios.first()
            )
            
            if not scenario:
                return Response(
                    {'error': 'No scenarios found for this model'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if not scenario.calculated_statements.exists():
                return Response(
                    {'detail': 'Run a successful calculation before exporting.'},
                    status=status.HTTP_409_CONFLICT
                )
            
            from .pdf_export import PDFExporter
            exporter = PDFExporter()
            pdf_buffer = exporter.export_scenario(scenario)
            
            response = HttpResponse(
                pdf_buffer.getvalue(),
                content_type='application/pdf'
            )
            response['Content-Disposition'] = f'attachment; filename="{model.name}_Report.pdf"'
            
            return response
            
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=False, methods=['post'])
    def parse_upload(self, request):
        """
        Parse an uploaded financial model file (Excel, CSV, PDF).
        POST /api/models/parse_upload/
        Body: multipart/form-data with 'file' field
        Returns structured sheet data for frontend viewer.
        """
        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            return Response({'error': 'No file provided'}, status=status.HTTP_400_BAD_REQUEST)
        
        filename = uploaded_file.name
        file_size = uploaded_file.size
        ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
        
        MAX_PREVIEW_ROWS = 500  # Preview rows for performance
        
        try:
            sheets = []
            total_cells = 0
            detected_type = 'Unknown'
            
            if ext in ('xlsx', 'xlsm', 'xls'):
                import openpyxl
                wb = openpyxl.load_workbook(uploaded_file, read_only=True, data_only=True)
                detected_type = 'Excel Workbook'
                
                for sheet_name in wb.sheetnames:
                    ws = wb[sheet_name]
                    rows_data = []
                    headers = []
                    max_col = 0
                    row_count = 0
                    
                    for row_idx, row in enumerate(ws.iter_rows(values_only=True)):
                        row_count += 1
                        # Convert row to serializable list
                        clean_row = []
                        for cell in row:
                            if cell is None:
                                clean_row.append(None)
                            elif isinstance(cell, (int, float)):
                                clean_row.append(round(float(cell), 4) if isinstance(cell, float) else cell)
                            else:
                                clean_row.append(str(cell)[:200])  # Truncate long strings
                        
                        max_col = max(max_col, len(clean_row))
                        total_cells += len([c for c in clean_row if c is not None])
                        
                        if row_idx == 0:
                            headers = [str(c) if c else f'Col {i+1}' for i, c in enumerate(clean_row)]
                        elif row_idx <= MAX_PREVIEW_ROWS:
                            rows_data.append(clean_row)
                    
                    sheets.append({
                        'name': sheet_name,
                        'headers': headers,
                        'rows': rows_data,
                        'totalRows': row_count,
                        'totalCols': max_col,
                    })
                
                wb.close()
            
            elif ext == 'csv':
                import csv
                detected_type = 'CSV File'
                content = uploaded_file.read().decode('utf-8-sig', errors='replace')
                reader = csv.reader(content.splitlines())
                
                headers = []
                rows_data = []
                row_count = 0
                max_col = 0
                
                for row_idx, row in enumerate(reader):
                    row_count += 1
                    clean_row = []
                    for cell in row:
                        try:
                            val = float(cell.replace(',', ''))
                            clean_row.append(round(val, 4))
                        except (ValueError, AttributeError):
                            clean_row.append(cell[:200] if cell else None)
                    
                    max_col = max(max_col, len(clean_row))
                    total_cells += len([c for c in clean_row if c is not None])
                    
                    if row_idx == 0:
                        headers = [str(c) if c else f'Col {i+1}' for i, c in enumerate(clean_row)]
                    elif row_idx <= MAX_PREVIEW_ROWS:
                        rows_data.append(clean_row)
                
                sheets.append({
                    'name': 'Sheet1',
                    'headers': headers,
                    'rows': rows_data,
                    'totalRows': row_count,
                    'totalCols': max_col,
                })
            
            elif ext == 'pdf':
                detected_type = 'PDF Document'
                # Basic PDF text extraction
                sheets.append({
                    'name': 'Document',
                    'headers': ['Content'],
                    'rows': [['PDF preview is not available. Please export as Excel for full data viewing.']],
                    'totalRows': 1,
                    'totalCols': 1,
                })
                total_cells = 1
            
            else:
                return Response({
                    'error': f'Unsupported file type: .{ext}'
                }, status=status.HTTP_400_BAD_REQUEST)
            
            return Response({
                'filename': filename,
                'fileSize': file_size,
                'sheets': sheets,
                'summary': {
                    'totalSheets': len(sheets),
                    'totalCells': total_cells,
                    'detectedType': detected_type,
                }
            })
        
        except Exception as e:
            return Response({
                'error': f'Failed to parse file: {str(e)}'
            }, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'])
    def import_as_calculated_model(self, request):
        """
        Disabled until structured Excel input-cell import is implemented.
        Previously keyword-matched row labels and marked models with no inputs as verified.
        """
        return Response(
            {
                'error': 'Direct Excel result import is temporarily disabled because it does not import model inputs. Create a model via the input form instead.',
                'status': 'disabled',
            },
            status=status.HTTP_501_NOT_IMPLEMENTED,
        )

    def _legacy_import_disabled(self, request):
        """Retained only as reference — unreachable."""
        data = request.data
        filename = data.get('filename', 'Imported Model')
        sheets = data.get('sheets', [])
        
        if not sheets:
            return Response({'error': 'No sheet data provided'}, status=status.HTTP_400_BAD_REQUEST)
            
        try:
            with transaction.atomic():
                # Create the model
                model = FinancialModel.objects.create(
                    name=f"Imported: {filename}",
                    owner=request.user,
                    status='active'
                )
                
                # Create the base scenario
                scenario = Scenario.objects.create(
                    model=model,
                    name='Imported Data',
                    scenario_type='base'
                )
                
                extracted_count = 0
                
                # Keywords to search for
                KEYWORD_MAP = {
                    'Total Revenue': ['total revenue', 'revenue', 'sales', 'total income'],
                    'COGS': ['cogs', 'cost of sales', 'direct costs', 'variable cost'],
                    'Gross Profit': ['gross profit', 'gp'],
                    'Total Operating Expenses': ['total operating expenses', 'operating expenses', 'opex', 'indirect costs', 'total expense'],
                    'EBITDA': ['ebitda', 'earnings before'],
                    'EBIT': ['ebit', 'operating profit'],
                    'Net Income': ['net income', 'pat', 'profit after tax', 'net profit'],
                    'Total Assets': ['total assets', 'total asset'],
                    'Total Liabilities': ['total liabilities', 'total liability'],
                    'Total Equity': ['total equity', 'shareholders equity', 'shareholder equity'],
                    'Cash': ['cash', 'closing cash', 'cash and cash equivalents'],
                    'Cash Flow from Operations': ['cash flow from operations', 'operating cash flow', 'cfo'],
                    'Cash Flow from Investing': ['cash flow from investing', 'investing cash flow', 'cfi'],
                    'Cash Flow from Financing': ['cash flow from financing', 'financing cash flow', 'cff'],
                    'Net Cash Flow': ['net cash flow', 'change in cash'],
                    'NPV': ['npv', 'net present value'],
                    'IRR (%)': ['irr', 'internal rate of return'],
                    'DSCR': ['dscr', 'debt service coverage ratio']
                }
                
                # Statement type mapping
                STMT_TYPE_MAP = {
                    'Total Revenue': 'is', 'COGS': 'is', 'Gross Profit': 'is', 'Total Operating Expenses': 'is', 'EBITDA': 'is', 'EBIT': 'is', 'Net Income': 'is',
                    'Total Assets': 'bs', 'Total Liabilities': 'bs', 'Total Equity': 'bs', 'Cash': 'bs',
                    'Cash Flow from Operations': 'cfs', 'Cash Flow from Investing': 'cfs', 'Cash Flow from Financing': 'cfs', 'Net Cash Flow': 'cfs',
                    'NPV': 'valuation', 'IRR (%)': 'valuation', 'DSCR': 'ratio'
                }
                
                for sheet in sheets:
                    headers = sheet.get('headers', [])
                    rows = sheet.get('rows', [])
                    
                    # 1. Identify year columns accurately
                    year_cols = []
                    for i, h in enumerate(headers):
                        h_str = str(h).strip().lower()
                        # Matches: "2024", "2025", "Year 1", "Y1", "FY2025"
                        if (h_str.isdigit() and len(h_str) == 4) or \
                           ('year' in h_str) or \
                           (h_str.startswith('y') and h_str[1:].isdigit()) or \
                           (h_str.startswith('fy') and h_str[2:].isdigit()):
                            
                            # Clean label for period (e.g. "Year 1" or "2025")
                            label = h_str.replace('fy', '').strip().title()
                            year_cols.append((i, label))
                    
                    if not year_cols:
                        continue 

                    # 2. Search for keyword matches in rows
                    for row in rows:
                        if not row or not any(row): continue
                        
                        # Check labels in first 2 columns (often labels are in A or B)
                        label_found = False
                        matched_label_key = None
                        
                        for label_idx in [0, 1]:
                            if label_idx >= len(row): continue
                            cell_val = str(row[label_idx]).strip().lower() if row[label_idx] else ""
                            if not cell_val: continue
                            
                            for clean_label, keywords in KEYWORD_MAP.items():
                                if any(k == cell_val or f" {k} " in f" {cell_val} " for k in keywords):
                                    label_found = True
                                    matched_label_key = clean_label
                                    break
                            if label_found: break
                        
                        if label_found and matched_label_key:
                            # Extract values from identified year columns
                            values_by_period = {}
                            for col_idx, period in year_cols:
                                if col_idx < len(row):
                                    val = row[col_idx]
                                    try:
                                        if val is not None:
                                            # Clean numeric value (handle strings like "$1,000")
                                            if isinstance(val, str):
                                                val = val.replace('$', '').replace(',', '').strip()
                                            values_by_period[period] = float(val)
                                    except (ValueError, TypeError):
                                        continue
                            
                            if values_by_period:
                                CalculatedStatement.objects.update_or_create(
                                    scenario=scenario,
                                    statement_type=STMT_TYPE_MAP[matched_label_key],
                                    line_item=matched_label_key,
                                    defaults={'values_by_period': values_by_period}
                                )
                                extracted_count += 1
                
                # Update calculation status
                model.last_calculated_at = timezone.now()
                model.save()
                
                return Response({
                    'status': 'success',
                    'message': f'Successfully extracted {extracted_count} metrics from the sheet.',
                    'model_id': model.id,
                    'scenario_id': scenario.id,
                    'extracted_items': extracted_count
                }, status=status.HTTP_201_CREATED)
                
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)



# ============================================================================
# SCENARIO VIEWSET
# ============================================================================

class ScenarioViewSet(viewsets.ModelViewSet):
    """
    Handles CRUD for Scenarios with complete input data
    """
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsPagination  # #12
    
    def get_queryset(self):
        return Scenario.objects.filter(model__owner=self.request.user)
    
    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return ScenarioCreateUpdateSerializer
        elif self.action == 'list':
            # Allow analytics page to request full detail via ?detail=true
            if self.request.query_params.get('detail') == 'true':
                return ScenarioDetailSerializer
            return ScenarioListSerializer
        return ScenarioDetailSerializer
    
    @action(detail=True, methods=['post'])
    def duplicate(self, request, pk=None):
        """
        Duplicate scenario with all inputs
        POST /api/scenarios/{id}/duplicate/
        Body: { "name": "New Scenario Name" }
        """
        original = self.get_object()
        new_name = request.data.get('name', f"{original.name} - Copy")
        
        try:
            with transaction.atomic():
                # Serialize original scenario data
                original_data = ScenarioDetailSerializer(original).data
                
                # Remove id and set new name
                original_data.pop('id', None)
                original_data.pop('created_at', None)
                original_data['name'] = new_name
                original_data['scenario_type'] = 'custom'
                original_data['model'] = original.model.id
                
                # Create new scenario
                serializer = ScenarioCreateUpdateSerializer(
                    data=original_data,
                    context={'request': request}
                )
                
                if serializer.is_valid():
                    new_scenario = serializer.save()
                    return Response(
                        ScenarioDetailSerializer(new_scenario).data,
                        status=status.HTTP_201_CREATED
                    )
                
                return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
                
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=True, methods=['post'])
    def calculate(self, request, pk=None):
        """
        Calculate this specific scenario
        POST /api/scenarios/{id}/calculate/
        """
        scenario = self.get_object()
        
        try:
            from .calculation_engine import CalculationEngine
            engine = CalculationEngine()
            result = engine.calculate_scenario(scenario, user=request.user)
            
            return Response({
                'status': 'success',
                'result': result
            }, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=True, methods=['post'])
    def sensitivity(self, request, pk=None):
        """
        Run a fast, memory-only calculation with overrides for Sensitivity Analysis.
        POST /api/scenarios/{id}/sensitivity/
        Body: {
            "revenue_growth_adj": 0.05,
            "opex_margin_adj": -0.02,
            ...
        }
        """
        scenario = self.get_object()
        overrides = request.data
        
        try:
            from .calculation_engine import CalculationEngine
            engine = CalculationEngine()
            result = engine.calculate_scenario(
                scenario, 
                user=request.user, 
                save_results=False, 
                overrides=overrides
            )
            
            return Response(result, status=status.HTTP_200_OK)
            
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=True, methods=['get'])
    def export_excel(self, request, pk=None):
        """
        Export scenario to Excel
        GET /api/scenarios/{id}/export_excel/
        """
        scenario = self.get_object()
        if not scenario.calculated_statements.exists():
            return Response(
                {'detail': 'Run a successful calculation before exporting.'},
                status=status.HTTP_409_CONFLICT
            )
        
        try:
            from .excel_export import ExcelExporter
            exporter = ExcelExporter()
            
            # Generate Excel file for this scenario
            excel_buffer = exporter.export_scenario(scenario)
            
            # Create response
            response = HttpResponse(
                excel_buffer.getvalue(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            )
            response['Content-Disposition'] = f'attachment; filename="{scenario.model.name}_{scenario.name}.xlsx"'
            
            return response
            
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)
    
    @action(detail=True, methods=['get'])
    def export_pdf(self, request, pk=None):
        """
        Export scenario to PDF
        GET /api/scenarios/{id}/export_pdf/
        """
        scenario = self.get_object()
        if not scenario.calculated_statements.exists():
            return Response(
                {'detail': 'Run a successful calculation before exporting.'},
                status=status.HTTP_409_CONFLICT
            )
        
        try:
            from .pdf_export import PDFExporter
            exporter = PDFExporter()
            
            # Generate PDF
            pdf_buffer = exporter.export_scenario(scenario)
            
            # Create response
            response = HttpResponse(
                pdf_buffer.getvalue(),
                content_type='application/pdf'
            )
            response['Content-Disposition'] = f'attachment; filename="{scenario.model.name}_{scenario.name}.pdf"'
            
            return response
            
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)


# ============================================================================
# RESULTS VIEWSET
# ============================================================================

class CalculatedStatementViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Read-only access to calculated statements
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = CalculatedStatementSerializer
    
    def get_queryset(self):
        return CalculatedStatement.objects.filter(
            scenario__model__owner=self.request.user
        )
    
    @action(detail=False, methods=['get'])
    def by_scenario(self, request):
        """
        Get all statements for a specific scenario
        GET /api/results/by_scenario/?scenario_id=1
        """
        scenario_id = request.query_params.get('scenario_id')
        
        if not scenario_id:
            return Response(
                {'error': 'scenario_id is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        statements = self.get_queryset().filter(scenario_id=scenario_id)
        
        # Group by statement type
        grouped = {}
        for stmt in statements:
            stmt_type = stmt.get_statement_type_display()
            if stmt_type not in grouped:
                grouped[stmt_type] = []
            grouped[stmt_type].append(self.get_serializer(stmt).data)
        
        return Response(grouped)


# ============================================================================
# TEMPLATE VIEWSET
# ============================================================================

class ModelTemplateViewSet(viewsets.ModelViewSet):
    """
    Manage reusable templates
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = ModelTemplateSerializer
    
    def get_queryset(self):
        # Users see their own templates + public templates + system templates
        return ModelTemplate.objects.filter(
            models.Q(created_by=self.request.user) |
            models.Q(is_public=True) |
            models.Q(is_system_template=True)
        ).distinct()
    
    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)
    
    @action(detail=True, methods=['post'])
    def apply_to_scenario(self, request, pk=None):
        """
        Apply template to an existing scenario
        POST /api/templates/{id}/apply_to_scenario/
        Body: { "scenario_id": 1 }
        """
        template = self.get_object()
        scenario_id = request.data.get('scenario_id')
        
        if not scenario_id:
            return Response(
                {'error': 'scenario_id is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            scenario = Scenario.objects.get(
                id=scenario_id,
                model__owner=request.user
            )
        except Scenario.DoesNotExist:
            return Response(
                {'error': 'Scenario not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        try:
            with transaction.atomic():
                # Load template data and apply to scenario
                template_data = template.template_data.copy()
                template_data['model'] = scenario.model.id
                template_data.pop('id', None)
                template_data.pop('created_at', None)
                
                serializer = ScenarioCreateUpdateSerializer(
                    scenario,
                    data=template_data,
                    partial=True,
                    context={'request': request}
                )
                
                if serializer.is_valid():
                    serializer.save()
                    return Response(
                        ScenarioDetailSerializer(scenario).data,
                        status=status.HTTP_200_OK
                    )
                
                return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
                
        except Exception as e:
            return Response({
                'error': str(e)
            }, status=status.HTTP_400_BAD_REQUEST)


# ============================================================================
# CALCULATION LOG VIEWSET
# ============================================================================

class CalculationLogViewSet(viewsets.ReadOnlyModelViewSet):
    """
    View calculation history and logs
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = CalculationLogSerializer
    
    def get_queryset(self):
        return CalculationLog.objects.filter(
            scenario__model__owner=self.request.user
        ).select_related('scenario', 'triggered_by')


# ============================================================================
# CHAT SESSIONS VIEWSET
# ============================================================================

class ChatSessionViewSet(viewsets.ModelViewSet):
    """
    Manage chat sessions and add messages
    """
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        return ChatSession.objects.filter(user=self.request.user)
    
    def get_serializer_class(self):
        if self.action == 'list':
            return ChatSessionListSerializer
        return ChatSessionDetailSerializer
        
    def perform_create(self, serializer):
        serializer.save(user=self.request.user)
        
    @action(detail=True, methods=['post'])
    def messages(self, request, pk=None):
        """Append a message to a session"""
        session = self.get_object()
        serializer = ChatMessageSerializer(data=request.data)
        
        if serializer.is_valid():
            serializer.save(session=session)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
            
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)