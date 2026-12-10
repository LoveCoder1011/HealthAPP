# Avenara — Women's Health Workspace

Avenara is a Python-based health workspace for organizing women's health records. It stores and analyzes blood parameters, reproductive health information, vitamin and micronutrient levels, medications, genetic data, and individual patient needs.

## 📚 Documentation

- **[HOW_TO_RUN.md](HOW_TO_RUN.md)** - Complete setup and developer guide ⭐ **START HERE FOR DEVELOPERS**
- **[DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md)** - Detailed development documentation and code patterns
- **[SETUP.md](SETUP.md)** - Quick setup guide (5 minutes)
- **[CONTRIBUTING.md](CONTRIBUTING.md)** - Contribution guidelines

## 🚀 Quick Start

```bash
# 1. Configure MongoDB and admin credentials in .env
#    Start a local MongoDB instance, or use a MongoDB Atlas connection string.

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the application
python app_web.py

# 4. Open http://localhost:5000 and sign in with ADMIN_USERNAME / ADMIN_PASSWORD
```

The web app stores clinical records in MongoDB. Copy `.env.example` to `.env` and set
`MONGODB_URI`, `ADMIN_USERNAME`, and a unique `ADMIN_PASSWORD` before starting it.
Existing SQLite records can be copied to MongoDB with `python migrate_sqlite_to_mongodb.py`;
the source SQLite file is not modified. Do not commit `.env` or use placeholder credentials
for a public deployment.

The patient portal supports read-only, patient-specific access. Self-registration verifies
the patient ID, date of birth, and registered email, then sends a one-time code through
Brevo SMTP. Configure the Brevo SMTP login, SMTP key, and a verified sender in `SMTP_*`
environment variables; never use a Brevo API key as the SMTP password.

Render deployment is configured by [`render.yaml`](render.yaml) (mirrored in
[`.render.yaml`](.render.yaml) as requested). Create a MongoDB Atlas database, then provide
`MONGODB_URI`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, and Brevo SMTP credentials as Render
environment variables. The blueprint also defines a separate newsletter cron service that
checks for due campaigns every minute; Render charges at least $1/month for each cron service.
Configure its MongoDB and SMTP environment variables as well as the web service's. Campaign
times use the admin's browser timezone. Existing verified accounts receive campaign emails
based on the administrator's consent confirmation; new accounts must opt in, and patients can
unsubscribe from future emails in their portal. In-app announcements are available to all
verified portal accounts. Locally, run `python newsletter_worker.py` on a schedule to process
campaigns. Never include personal health information in campaign content.

## Features

### Patient and Staff Interfaces

- **Clinical workspace** for staff: dashboard, patient management, and clinical data entry.
- **Patient portal** at `/portal`: separate email/password sign-in with read-only access to
  the signed-in patient's own record.
- **Avenara assistant** is available as a sticky chat on every page, explains app features and
  general health topics, discusses privacy, and directs patients to support or a doctor.
- **Customer support** at `/support` provides account, privacy, urgent-care, and consultation
  guidance.
- **Medical doctor care** at `/portal/doctors` includes doctor profiles and credentials,
  consultation requests, private text chat, voice-note recording, and peer-to-peer audio calls.
  The staff care console at `/admin/care` receives requests and lets the care team reply or join calls.
- **Verified self-registration** matches patient ID, date of birth, and the email on file,
  then verifies through a time-limited Brevo SMTP code.
- **Staff-assisted portal setup** is available while adding a patient: enter an optional
  temporary password to create their portal account, and have them change it at first
  sign-in. Leave it blank for the patient to use verified self-registration.
- **Role isolation** prevents patient accounts from opening staff or admin routes.
- **Admin portal management** lets staff reset a patient's temporary password, which must be changed at next sign-in, and send plain-text email to a patient portal address on file.
- **Patient newsletters** support one-time, weekly, and monthly schedules, email delivery, and dismissible in-app announcements.

### Core Functionality

- **Patient Management**: Complete patient information system with unique patient IDs
- **Blood Parameters Tracking**: Store and track comprehensive blood test results including:
  - Complete Blood Count (CBC)
  - Metabolic Panel
  - Lipid Panel
  - Thyroid Function Tests
  - Iron Studies
  - **Protein Levels** (Total Protein, Albumin, Globulin, A/G Ratio, CRP, HbA1c)

- **Reproductive Health**: Track menstrual cycles, hormone levels, pregnancy status, and reproductive health conditions

- **Vitamin Level Tracking**: Continuous monitoring of all vitamins (A, D, E, K, B-complex, C) with:
  - Automatic deficiency/excess detection
  - Trend analysis over time
  - Reference range comparisons

- **Micronutrient Monitoring**: Track essential minerals and nutrients including:
  - Calcium, Magnesium, Phosphorus
  - Potassium, Sodium
  - Zinc, Selenium, Copper, Manganese, Chromium, Molybdenum
  - Omega-3, Omega-6, Coenzyme Q10

- **Medication Management**: Track prescriptions, dosages, frequencies, and medication history
  - **Active Medications**
  - **Inactive/Discontinued Medications** with discontinuation reasons

- **Genetic Data Storage**: Store genetic test results including:
  - MTHFR variants (C677T, A1298C)
  - BRCA1/BRCA2 mutations
  - Custom genetic test data
  - Clinical interpretations and recommendations

- **Gynecological Risk Indicators**: Comprehensive risk assessment including:
  - Family and personal cancer history
  - Reproductive risk factors
  - Biomarkers (CA-125, HE4, ROMA)
  - Screening dates and results
  - Risk level assessment

- **Patient Needs**: Document individual patient requirements including:
  - Dietary restrictions and preferences
  - Activity levels
  - Health goals
  - Lifestyle factors

### Analysis & Insights

- **Automated Deficiency Detection**: Identifies vitamins and micronutrients below reference ranges
- **Excess Level Alerts**: Flags elevated levels that may require attention
- **Trend Analysis**: Tracks changes in vitamin/micronutrient levels over time
- **Genetic-Based Recommendations**: Provides insights based on genetic variants (e.g., MTHFR mutations affecting folate metabolism)
- **Medication Recommendations**: Suggests supplements based on detected deficiencies
- **Comprehensive Health Reports**: Generates detailed insights combining all available data

### Advanced Dashboard

- **Real-time Statistics**: Patient counts, medication tracking, test activity
- **Health Profiling**: 
  - Patients with protein level issues
  - Patients with inactive/discontinued medications
  - Patients with gynecological risk indicators
- **Quick Access**: Direct links to patient records and insights

## Installation

### Prerequisites

- Python 3.7 or higher
- pip (Python package installer)

### Setup Steps

1. **Clone or download the application files**

2. **Install required dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

3. **Run the application**:

   **Option 1: Web Application (Recommended)**
   ```bash
   python app_web.py
   ```
   Then open your browser and navigate to: **http://localhost:5000**
   
   **Option 2: Desktop GUI Application**
   ```bash
   python app.py
   ```

The web application uses the MongoDB database configured by `MONGODB_URI`. The optional
SQLite migration tool leaves `health_database.db` intact.

## Usage Guide

### Getting Started

1. **Add a Patient**: 
   - Go to the "Patients" tab
   - Fill in patient information (Patient ID is required and must be unique)
   - Click "Add New"

2. **Enter Clinical Data**:
   - Select a patient from the dropdown in any data entry tab
   - Fill in the relevant information
   - Click "Save" to store the data

3. **View Insights**:
   - Go to the "Insights & Analysis" tab
   - Select a patient
   - Click "Generate Insights" to see comprehensive health analysis

### Data Entry Tips

- **Dates**: Use YYYY-MM-DD format (e.g., 2024-01-15)
- **Numeric Values**: Enter only numbers for test results (decimals allowed)
- **Optional Fields**: Leave fields blank if data is not available
- **Patient Selection**: Always select a patient before entering data in other tabs

### Understanding Insights

The Insights tab provides:

- **Deficiencies**: Vitamins/micronutrients below normal ranges with percentage below normal
- **Excesses**: Elevated levels above normal ranges
- **Trends**: Whether levels are increasing, decreasing, or stable over time
- **Genetic Insights**: Implications of genetic variants on health and supplementation
- **Recommendations**: Actionable suggestions based on all available data

## Database Structure

The web application stores records in MongoDB collections:

- `patients`: Patient demographic information
- `blood_parameters`: Blood test results (including protein levels)
- `reproductive_health`: Reproductive health records
- `vitamin_levels`: Vitamin test results with timestamps
- `micronutrient_levels`: Micronutrient test results
- `medications`: Medication prescriptions and history (with status tracking)
- `genetic_data`: Genetic test results
- `patient_needs`: Individual patient requirements
- `gynecological_risk_indicators`: Risk assessment data
- `admin_events`: Minimal administrator sign-in audit events
- `care_consultations`: Patient consultation requests and status
- `care_messages`: Patient/doctor text messages and stored voice notes
- `care_calls`: Temporary WebRTC call signaling state, cleared when a call ends

## Reference Ranges

The application uses standard medical reference ranges for vitamins and micronutrients. These can be customized in `analysis.py` if needed.

### Example Reference Ranges:
- **Vitamin D**: 30-100 ng/mL (optimal range)
- **Vitamin B12**: 200-900 pg/mL
- **Folate (B9)**: 4-20 ng/mL
- **Calcium**: 8.5-10.5 mg/dL
- **Magnesium**: 1.7-2.2 mg/dL

### Protein Reference Ranges:
- **Total Protein**: 6.0-8.3 g/dL
- **Albumin**: 3.5-5.0 g/dL
- **C-Reactive Protein**: <3.0 mg/L (normal)
- **Hemoglobin A1c**: <5.7% (normal)

## Important Notes

- **Data Privacy**: This application stores sensitive health information. Ensure proper security measures are in place
- **Backup**: Back up the configured MongoDB database; the SQLite source file is retained only for migration
- **Medical Disclaimer**: This application is a data management tool and does not provide medical advice. Always consult healthcare professionals for medical decisions
- **Patient ID**: Patient IDs must be unique and are used as the primary identifier

## Troubleshooting

### Database Errors
- Check `MONGODB_URI` and `MONGODB_DATABASE` in `.env`, and confirm the MongoDB instance allows network access
- Configure `ADMIN_USERNAME` and a unique `ADMIN_PASSWORD` before signing in
- Use `python migrate_sqlite_to_mongodb.py` to import legacy SQLite records; do not delete the source file unless it has been backed up

### Date Format Errors
- Always use YYYY-MM-DD format for dates
- Example: 2024-01-15 (not 01/15/2024 or 15-01-2024)

### Patient Selection Issues
- Click "Refresh Patients" if patient list doesn't update
- Ensure patient is added in the Patients tab before entering other data

### Port Already in Use
- Change port in `app_web.py`: `app.run(debug=True, host='0.0.0.0', port=5001)`

## For Developers

See **[HOW_TO_RUN.md](HOW_TO_RUN.md)** for complete developer documentation including:
- Project structure
- Code organization
- Adding new features
- Database management
- Performance optimization
- Testing guidelines

## Future Enhancements

Potential features for future versions:
- Export reports to PDF
- Data visualization charts and graphs
- Multi-user support with authentication
- Cloud database integration
- Mobile app companion
- Integration with lab systems
- Automated reminder system for follow-up tests

## License

This application is provided as-is for health data management purposes.

## Support

For issues or questions:
1. Check `HOW_TO_RUN.md` for setup issues
2. Review `DEVELOPER_GUIDE.md` for development questions
3. Check error messages in terminal/console
4. Verify database schema with `python verify_database.py`
