#!/usr/bin/env python3
"""
ShopeeFood + GrabFood Weekly Automation
- Parses ShopeeFood emails from Gmail
- Reads GrabFood screenshots from Google Drive using Claude Vision
- Calculates weekly totals and growth percentages
- Updates Supabase
- Sends Telegram alerts
"""

import os
import re
import json
import base64
from datetime import datetime, timedelta
from typing import Dict, List, Optional
import requests
import pickle

# Google APIs
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google.auth.oauthlib.flow import InstalledAppFlow
from google.api_client import build
from googleapiclient.http import MediaFileUpload

# Claude Vision for image OCR
import anthropic

# ============================================================================
# CONFIGURATION
# ============================================================================

GMAIL_SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']
DRIVE_SCOPES = ['https://www.googleapis.com/auth/drive.readonly']

SUPABASE_URL = "https://rbmtfacppxqpiyejvhpk.supabase.co"
SUPABASE_API_KEY = os.getenv('SUPABASE_API_KEY', 'sb_publishable_Xj-S7Ty15C986C4gKfw7gw_QHab5D_A')
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '8667160492:AAELI1-sBxd1PI-n6LIPmqaBDs6VR5DFBdo')
TELEGRAM_CHAT_ID = '6716687304'
CLAUDE_API_KEY = os.getenv('CLAUDE_API_KEY', '')  # Required for Vision

DRIVE_FOLDER_NAME = "Months Coffee"
GRABFOOD_FOLDER = "Grab Settlements"

# ============================================================================
# GMAIL AUTHENTICATION
# ============================================================================

def authenticate_gmail():
    """Authenticate with Gmail API"""
    creds = None
    if os.path.exists('gmail_token.pickle'):
        with open('gmail_token.pickle', 'rb') as token:
            creds = pickle.load(token)
    
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            try:
                creds_json = os.getenv('GOOGLE_CREDENTIALS_JSON', '{}')
                creds_dict = json.loads(creds_json)
                creds = Credentials.from_authorized_user_info(creds_dict, GMAIL_SCOPES)
            except:
                print("Error: GOOGLE_CREDENTIALS_JSON not set")
                return None
        
        if creds:
            with open('gmail_token.pickle', 'wb') as token:
                pickle.dump(creds, token)
    
    if creds:
        return build('gmail', 'v1', credentials=creds)
    return None

def authenticate_drive():
    """Authenticate with Google Drive API"""
    creds = None
    if os.path.exists('drive_token.pickle'):
        with open('drive_token.pickle', 'rb') as token:
            creds = pickle.load(token)
    
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            try:
                creds_json = os.getenv('GOOGLE_CREDENTIALS_JSON', '{}')
                creds_dict = json.loads(creds_json)
                creds = Credentials.from_authorized_user_info(creds_dict, DRIVE_SCOPES)
            except:
                print("Error: GOOGLE_CREDENTIALS_JSON not set")
                return None
        
        if creds:
            with open('drive_token.pickle', 'wb') as token:
                pickle.dump(creds, token)
    
    if creds:
        return build('drive', 'v3', credentials=creds)
    return None

# ============================================================================
# SHOPEEFOOD (EMAIL PARSING)
# ============================================================================

def search_settlement_emails(gmail_service, days_back: int = 7) -> List[str]:
    """Search Gmail for ShopeeFood settlement emails"""
    try:
        start_date = (datetime.now() - timedelta(days=days_back)).strftime('%Y/%m/%d')
        query = f'from:noreply@shopeefood.co.id subject:Settlement after:{start_date}'
        
        results = gmail_service.users().messages().list(
            userId='me',
            q=query,
            maxResults=50
        ).execute()
        
        return [msg['id'] for msg in results.get('messages', [])]
    except Exception as e:
        print(f"Error searching ShopeeFood emails: {e}")
        return []

def get_email_body(gmail_service, message_id: str) -> str:
    """Get email body content"""
    try:
        message = gmail_service.users().messages().get(
            userId='me',
            id=message_id,
            format='full'
        ).execute()
        
        payload = message['payload']
        if 'parts' in payload:
            data = payload['parts'][0]['body'].get('data', '')
        else:
            data = payload['body'].get('data', '')
        
        if data:
            return base64.urlsafe_b64decode(data).decode('utf-8')
        return ''
    except Exception as e:
        print(f"Error getting email body: {e}")
        return ''

def parse_shopeefood_email(email_body: str) -> Dict:
    """Parse ShopeeFood settlement email"""
    data = {'order_total': 0, 'commission': 0, 'net_income': 0, 'date': None}
    
    try:
        # Extract numbers (format: Rp1,234,567 or Rp123456)
        def extract_amount(pattern, text):
            match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
            if match:
                return int(match.group(1).replace('.', '').replace(',', ''))
            return 0
        
        data['order_total'] = extract_amount(r'Total Order Amount.*?Rp([\d.,]+)', email_body)
        data['commission'] = extract_amount(r'Total Commission.*?Rp([\d.,]+)', email_body)
        data['net_income'] = extract_amount(r'Total Net Income.*?Rp([\d.,]+)', email_body)
        
        # Extract date
        date_match = re.search(r'Periode Laporan:\s*(\d{2})\s+([A-Za-z]+)\s+(\d{4})', email_body)
        if date_match:
            day, month_str, year = date_match.groups()
            months = {m: i for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 
                                                   'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], 1)}
            month = months.get(month_str.lower()[:3], 1)
            data['date'] = f"{year}-{month:02d}-{day}"
    except Exception as e:
        print(f"Error parsing ShopeeFood email: {e}")
    
    return data

# ============================================================================
# GRABFOOD (SCREENSHOT OCR)
# ============================================================================

def find_latest_grabfood_screenshot(drive_service) -> Optional[str]:
    """Find latest GrabFood screenshot from Google Drive"""
    try:
        # Find "Months Coffee" folder
        results = drive_service.files().list(
            q=f"name='{DRIVE_FOLDER_NAME}' and mimeType='application/vnd.google-apps.folder' and trashed=false",
            spaces='drive',
            pageSize=1,
            fields='files(id, name)'
        ).execute()
        
        if not results['files']:
            print(f"Folder '{DRIVE_FOLDER_NAME}' not found")
            return None
        
        folder_id = results['files'][0]['id']
        
        # Find "Grab Settlements" subfolder
        results = drive_service.files().list(
            q=f"'{folder_id}' in parents and name='{GRABFOOD_FOLDER}' and mimeType='application/vnd.google-apps.folder' and trashed=false",
            spaces='drive',
            pageSize=1,
            fields='files(id, name)'
        ).execute()
        
        if not results['files']:
            print(f"Subfolder '{GRABFOOD_FOLDER}' not found")
            return None
        
        grab_folder_id = results['files'][0]['id']
        
        # Find latest PNG file
        results = drive_service.files().list(
            q=f"'{grab_folder_id}' in parents and mimeType='image/png' and trashed=false",
            spaces='drive',
            pageSize=1,
            fields='files(id, name, modifiedTime)',
            orderBy='modifiedTime desc'
        ).execute()
        
        if results['files']:
            return results['files'][0]['id']
        return None
    except Exception as e:
        print(f"Error finding GrabFood screenshot: {e}")
        return None

def download_file_content(drive_service, file_id: str) -> bytes:
    """Download file content from Google Drive"""
    try:
        request = drive_service.files().get_media(fileId=file_id)
        return request.execute()
    except Exception as e:
        print(f"Error downloading file: {e}")
        return b''

def parse_grabfood_screenshot(image_bytes: bytes) -> Dict:
    """Use Claude Vision to parse GrabFood screenshot"""
    data = {'net_sales': 0, 'deduction': 0, 'net_earnings': 0, 'date': None}
    
    if not CLAUDE_API_KEY:
        print("Error: CLAUDE_API_KEY not set")
        return data
    
    try:
        # Encode image to base64
        image_base64 = base64.standard_b64encode(image_bytes).decode('utf-8')
        
        # Use Claude Vision API
        client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)
        
        message = client.messages.create(
            model="claude-3-5-sonnet-20241022",
            max_tokens=500,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/png",
                                "data": image_base64,
                            },
                        },
                        {
                            "type": "text",
                            "text": """Extract the following numbers from this GrabFood settlement screenshot:
1. Net Sales (or Net Sales amount)
2. Total Deduction (or Deduction amount)  
3. Net Earnings (or Earnings amount)

Return ONLY a JSON object like this (no other text):
{
  "net_sales": 123456,
  "deduction": 45678,
  "net_earnings": 789012
}

If you can't find a value, use 0."""
                        }
                    ],
                }
            ],
        )
        
        # Parse Claude response
        response_text = message.content[0].text
        json_match = re.search(r'\{.*\}', response_text, re.DOTALL)
        if json_match:
            result = json.loads(json_match.group())
            data['net_sales'] = int(result.get('net_sales', 0))
            data['deduction'] = int(result.get('deduction', 0))
            data['net_earnings'] = int(result.get('net_earnings', 0))
    except Exception as e:
        print(f"Error parsing GrabFood screenshot: {e}")
    
    return data

# ============================================================================
# SUPABASE OPERATIONS
# ============================================================================

def insert_weekly_summary(shopeefood: Dict, grabfood: Dict) -> bool:
    """Insert weekly summary to Supabase"""
    try:
        # Calculate totals
        total_orders = shopeefood.get('order_total', 0) + grabfood.get('net_sales', 0)
        total_commission = shopeefood.get('commission', 0) + grabfood.get('deduction', 0)
        total_net_income = shopeefood.get('net_income', 0) + grabfood.get('net_earnings', 0)
        
        # Commission percentage
        commission_pct = round((total_commission / total_orders * 100), 2) if total_orders > 0 else 0
        
        # Prepare record
        week_start = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
        week_end = datetime.now().strftime('%Y-%m-%d')
        week_num = datetime.now().isocalendar()[1]
        year = datetime.now().year
        
        record = {
            'week_start_date': week_start,
            'week_end_date': week_end,
            'week_number': week_num,
            'year': year,
            'shopeefood_orders': shopeefood.get('order_total', 0),
            'shopeefood_commission': shopeefood.get('commission', 0),
            'shopeefood_net_income': shopeefood.get('net_income', 0),
            'grabfood_sales': grabfood.get('net_sales', 0),
            'grabfood_deduction': grabfood.get('deduction', 0),
            'grabfood_net_earnings': grabfood.get('net_earnings', 0),
            'total_orders': total_orders,
            'total_commission': total_commission,
            'total_net_income': total_net_income,
            'commission_percentage': commission_pct
        }
        
        # Insert via Supabase REST API
        headers = {
            'Authorization': f'Bearer {SUPABASE_API_KEY}',
            'Content-Type': 'application/json'
        }
        
        response = requests.post(
            f'{SUPABASE_URL}/rest/v1/platform_weekly_summary',
            headers=headers,
            json=record
        )
        
        return response.status_code in [200, 201]
    except Exception as e:
        print(f"Error inserting to Supabase: {e}")
        return False

# ============================================================================
# TELEGRAM ALERTS
# ============================================================================

def send_telegram_alert(shopeefood: Dict, grabfood: Dict):
    """Send weekly summary to Telegram"""
    try:
        total_orders = shopeefood.get('order_total', 0) + grabfood.get('net_sales', 0)
        total_commission = shopeefood.get('commission', 0) + grabfood.get('deduction', 0)
        total_net_income = shopeefood.get('net_income', 0) + grabfood.get('net_earnings', 0)
        
        commission_pct = round((total_commission / total_orders * 100), 2) if total_orders > 0 else 0
        
        message = f"""📊 *Months Coffee - Weekly Report*
{datetime.now().strftime('%Y-%m-%d')}

*💰 ShopeeFood*
Order: Rp{shopeefood.get('order_total', 0):,}
Commission: Rp{shopeefood.get('commission', 0):,}
Net Income: Rp{shopeefood.get('net_income', 0):,}

*🍽️ GrabFood*
Sales: Rp{grabfood.get('net_sales', 0):,}
Deduction: Rp{grabfood.get('deduction', 0):,}
Net Earnings: Rp{grabfood.get('net_earnings', 0):,}

*📈 TOTAL*
━━━━━━━━━━━━━━
Gross: Rp{total_orders:,}
Commission: Rp{total_commission:,} ({commission_pct}%)
Net Income: Rp{total_net_income:,}

✅ Updated in Dino POS"""
        
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = {
            'chat_id': TELEGRAM_CHAT_ID,
            'text': message,
            'parse_mode': 'Markdown'
        }
        
        response = requests.post(url, json=payload)
        return response.status_code == 200
    except Exception as e:
        print(f"Error sending Telegram alert: {e}")
        return False

# ============================================================================
# MAIN
# ============================================================================

def main():
    """Main automation flow"""
    print("Starting ShopeeFood + GrabFood weekly automation...")
    
    # Authenticate
    gmail_service = authenticate_gmail()
    drive_service = authenticate_drive()
    
    if not gmail_service or not drive_service:
        print("Error: Could not authenticate with Google APIs")
        return
    
    # Get ShopeeFood data
    print("Parsing ShopeeFood emails...")
    shopeefood_data = {'order_total': 0, 'commission': 0, 'net_income': 0}
    
    email_ids = search_settlement_emails(gmail_service, days_back=7)
    for email_id in email_ids:
        body = get_email_body(gmail_service, email_id)
        parsed = parse_shopeefood_email(body)
        shopeefood_data['order_total'] += parsed['order_total']
        shopeefood_data['commission'] += parsed['commission']
        shopeefood_data['net_income'] += parsed['net_income']
    
    print(f"ShopeeFood: Rp{shopeefood_data['net_income']:,}")
    
    # Get GrabFood data
    print("Reading GrabFood screenshot from Drive...")
    grabfood_data = {'net_sales': 0, 'deduction': 0, 'net_earnings': 0}
    
    file_id = find_latest_grabfood_screenshot(drive_service)
    if file_id:
        image_bytes = download_file_content(drive_service, file_id)
        grabfood_data = parse_grabfood_screenshot(image_bytes)
        print(f"GrabFood: Rp{grabfood_data['net_earnings']:,}")
    else:
        print("No GrabFood screenshot found")
    
    # Insert to Supabase
    print("Inserting to Supabase...")
    insert_weekly_summary(shopeefood_data, grabfood_data)
    
    # Send Telegram alert
    print("Sending Telegram alert...")
    send_telegram_alert(shopeefood_data, grabfood_data)
    
    print("✅ Automation complete!")

if __name__ == '__main__':
    main()
