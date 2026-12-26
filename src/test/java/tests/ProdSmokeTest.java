package tests;

import base.BaseTest;
import org.testng.Assert;
import org.testng.annotations.Test;
import pages.AboutYouScreen;
import pages.BasePage;
import pages.DomesticWorkerScreen;
import pages.FamilyHealthScreen;
import pages.HomeInsuranceScreen;
import pages.HomeScreen;
import pages.IncomeInsuranceScreen;
import pages.IndividualHealthScreen;
import pages.MalpracticeScreen;
import pages.MotorCoverageSelectionScreen;
import pages.OtpModal;
import pages.PetScreen;
import pages.QuoteScreen;
import pages.TravelAboutYouScreen;
import org.testng.SkipException;
import utils.PerformanceBenchmark;
import utils.TestConfig;
import utils.TestDataBuilder;

/**
 * Safe Production Smoke & Quote Verification Suite (sa.com.tree.digital.insurance).
 *
 * Verifies live Production journeys end-to-end up to Quote / Plan Selection
 * using the approved Production QA identity tuple from config/prod.properties,
 * and strictly stops BEFORE Pay now / policy issuance.
 */
public class ProdSmokeTest extends BaseTest {

    @Test(priority = 1, groups = {"prod", "smoke", "motor"}, description = "PROD Smoke: Motor Insurance Quote Generation (Stops Before Payment)")
    public void testProdMotorQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        String sequenceNumber = TestConfig.sequenceNumber();
        System.out.println("=== [PROD SMOKE] Motor Quote (ID=" + nationalId + ", Seq=" + sequenceNumber + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickMotorProduct();

        MotorCoverageSelectionScreen coverageScreen = new MotorCoverageSelectionScreen();
        Assert.assertTrue(coverageScreen.waitForScreenLoaded(12), "PROD Motor Coverage Selection screen did not load!");
        coverageScreen.clickInsureNow();

        PerformanceBenchmark.startStage("Prod_Motor_Quote");
        AboutYouScreen aboutYouScreen = new AboutYouScreen();
        aboutYouScreen.selectNewInsuranceTab();
        aboutYouScreen.selectSequenceNumberRadio();
        aboutYouScreen.enterSequenceNumber(sequenceNumber);
        aboutYouScreen.enterNationalId(nationalId);
        aboutYouScreen.selectDob();
        aboutYouScreen.enterPhoneNumber(TestConfig.phone());
        aboutYouScreen.selectPolicyStartDate();
        aboutYouScreen.clickPrivacyCheckbox();
        aboutYouScreen.clickNext();

        OtpModal otpModal = new OtpModal();
        otpModal.enterOtp(TestConfig.otp());

        QuoteScreen quoteScreen = new QuoteScreen();
        Assert.assertTrue(quoteScreen.isPageLoaded(), "PROD Motor Quote Screen did not load!");
        PerformanceBenchmark.stopStage("Prod_Motor_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Motor Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 2, groups = {"prod", "smoke", "travel"}, description = "PROD Smoke: Travel Insurance Quote Generation (Stops Before Payment)")
    public void testProdTravelQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        System.out.println("=== [PROD SMOKE] Travel Quote (ID=" + nationalId + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickTravelProduct();

        TravelAboutYouScreen travelScreen = new TravelAboutYouScreen();
        travelScreen.clickInsureNowIfPresent();
        travelScreen.handleInitialTripInfoIfPresent(nationalId, TestConfig.phone());
        travelScreen.dismissOtpIfPresent();

        PerformanceBenchmark.startStage("Prod_Travel_Quote");
        travelScreen.selectSingleTrip();
        travelScreen.selectDestination("Worldwide");
        travelScreen.selectDepartureDate();
        travelScreen.selectReturnDate();
        travelScreen.selectTravelerType("Individual");
        travelScreen.enterEmailIfPresent(TestDataBuilder.DEFAULT_EMAIL);
        travelScreen.clickPrivacyCheckbox();
        travelScreen.clickNext();
        travelScreen.answerAllDeclarationQuestions(false);
        travelScreen.clickDeclarationProceed();
        travelScreen.waitForPlanSelectionScreen();

        PerformanceBenchmark.stopStage("Prod_Travel_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Travel Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 3, groups = {"prod", "smoke", "home"}, description = "PROD Smoke: Home Insurance Quote Generation (Stops Before Payment)")
    public void testProdHomeQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        System.out.println("=== [PROD SMOKE] Home Quote (ID=" + nationalId + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickHomeInsuranceProduct();

        HomeInsuranceScreen homeInsScreen = new HomeInsuranceScreen();
        homeInsScreen.clickInsureNowIfPresent();

        PerformanceBenchmark.startStage("Prod_Home_Quote");
        homeInsScreen.fillPolicyholderDetails(nationalId, TestConfig.phone(), TestDataBuilder.generateUniqueEmail());
        homeInsScreen.acceptPrivacyNotice();
        homeInsScreen.clickNext();

        OtpModal otpModal = new OtpModal();
        otpModal.enterOtp(TestConfig.otp());

        homeInsScreen.waitForPlanSelectionScreen();
        PerformanceBenchmark.stopStage("Prod_Home_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Home Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 4, groups = {"prod", "smoke", "income"}, description = "PROD Smoke: Income Protection Quote Generation (Stops Before Payment)")
    public void testProdIncomeQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        System.out.println("=== [PROD SMOKE] Income Protection Quote (ID=" + nationalId + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickIncomeProduct();

        IncomeInsuranceScreen incomeScreen = new IncomeInsuranceScreen();
        incomeScreen.clickInsureNowIfPresent();

        PerformanceBenchmark.startStage("Prod_Income_Quote");
        incomeScreen.fillApplicantDetails(nationalId, TestConfig.phone(), TestDataBuilder.generateUniqueEmail());
        incomeScreen.selectDob();
        incomeScreen.acceptPrivacyNotice();
        incomeScreen.clickNext();

        OtpModal otpModal = new OtpModal();
        otpModal.enterOtp(TestConfig.otp());

        incomeScreen.fillEmploymentDetails("Employed", "15000", "Software Engineer");
        incomeScreen.clickEmploymentProceed();
        incomeScreen.answerAllDeclarationQuestions(false);
        incomeScreen.clickDeclarationProceed();
        incomeScreen.waitForPlanSelectionScreen();

        PerformanceBenchmark.stopStage("Prod_Income_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Income Protection Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 5, groups = {"prod", "smoke", "pet"}, description = "PROD Smoke: Pet Insurance Quote Generation (Stops Before Payment)")
    public void testProdPetQuoteSmoke() {
        System.out.println("=== [PROD SMOKE] Pet Quote (Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickPetProduct();

        PetScreen petScreen = new PetScreen();
        petScreen.clickInsureNowIfPresent();

        PerformanceBenchmark.startStage("Prod_Pet_Quote");
        String email = TestDataBuilder.generateUniqueEmail();
        petScreen.fillAboutYourPet("Buddy", "Woof", 2, 6, "Male", "Riyadh", email, TestConfig.phone());
        petScreen.answerAllDeclarationQuestions(false);
        petScreen.clickDeclarationProceed();
        petScreen.waitForPlanSelectionScreen();

        PerformanceBenchmark.stopStage("Prod_Pet_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Pet Insurance Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 6, groups = {"prod", "smoke", "malpractice"}, description = "PROD Smoke: Medical Malpractice Quote Generation (Stops Before Payment)")
    public void testProdMalpracticeQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        System.out.println("=== [PROD SMOKE] Malpractice Quote (ID=" + nationalId + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickMalpracticeProduct();

        MalpracticeScreen malpScreen = new MalpracticeScreen();
        malpScreen.clickInsureNowIfPresent();

        PerformanceBenchmark.startStage("Prod_Malpractice_Quote");
        String prodEmail = TestDataBuilder.generateUniqueEmail();
        malpScreen.fillPractitionerDetails(nationalId, TestConfig.phone(), prodEmail);
        malpScreen.selectDob();
        malpScreen.selectProfession("Acute Care Surgery");
        malpScreen.fillPractitionerDetails(nationalId, TestConfig.phone(), prodEmail);
        malpScreen.enterLicenseNumber("SCFHS-8947219");
        malpScreen.enterHospitalName("King Faisal Specialist Hospital");
        malpScreen.selectPriorInsurance(false);
        malpScreen.acceptPrivacyNotice();
        malpScreen.clickNext();

        OtpModal otpModal = new OtpModal();
        otpModal.enterOtp(TestConfig.otp());

        malpScreen.waitForQuoteScreen();
        PerformanceBenchmark.stopStage("Prod_Malpractice_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Medical Malpractice Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 7, groups = {"prod", "smoke", "domestic-worker"}, description = "PROD Smoke: Domestic Worker Quote Generation (Stops Before Payment)")
    public void testProdDomesticWorkerQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        System.out.println("=== [PROD SMOKE] Domestic Worker Quote (ID=" + nationalId + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickDomesticWorkerProduct();

        DomesticWorkerScreen dwScreen = new DomesticWorkerScreen();
        dwScreen.clickInsureNowIfPresent();

        PerformanceBenchmark.startStage("Prod_DomesticWorker_Quote");
        dwScreen.fillSponsorDetails(nationalId, TestConfig.phone(), TestDataBuilder.generateUniqueEmail());
        dwScreen.selectSponsorDob();
        dwScreen.acceptPrivacyNotice();
        dwScreen.clickNext();

        OtpModal otpModal = new OtpModal();
        otpModal.enterOtp(TestConfig.otp());

        dwScreen.clickProceedToQuote();
        if (BasePage.uatElmDependentBlocked) {
            throw new SkipException("PROD Domestic Worker sponsor has no eligible workers registered under test ID.");
        }
        dwScreen.waitForQuoteScreen();
        PerformanceBenchmark.stopStage("Prod_DomesticWorker_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Domestic Worker Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 8, groups = {"prod", "smoke", "health", "individual-health"}, description = "PROD Smoke: Individual Health Quote Generation (Stops Before Payment)")
    public void testProdIndividualHealthQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        System.out.println("=== [PROD SMOKE] Individual Health Quote (ID=" + nationalId + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickHealthInsuranceProduct();

        IndividualHealthScreen healthScreen = new IndividualHealthScreen();
        healthScreen.clickInsureNowIfPresent();

        PerformanceBenchmark.startStage("Prod_IndividualHealth_Quote");
        healthScreen.fillApplicantDetails(nationalId, TestConfig.phone(), TestDataBuilder.generateUniqueEmail());
        healthScreen.selectDob();
        healthScreen.selectGenderIfPrompted("Male");
        healthScreen.selectMaritalStatusIfPrompted("Married");
        healthScreen.acceptPrivacyNotice();
        healthScreen.clickNext();

        OtpModal otpModal = new OtpModal();
        otpModal.enterOtp(TestConfig.otp());

        healthScreen.clickProceedToQuote();
        healthScreen.answerAllDeclarationQuestions(false);
        healthScreen.clickDeclarationProceed();
        if (BasePage.uatElmDependentBlocked) {
            throw new SkipException("PROD Individual Health blocked by Elm dependent eligibility check for test ID.");
        }
        healthScreen.waitForPlanSelectionScreen();
        PerformanceBenchmark.stopStage("Prod_IndividualHealth_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Individual Health Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }

    @Test(priority = 9, groups = {"prod", "smoke", "health", "family-health"}, description = "PROD Smoke: Family Health Quote Generation (Stops Before Payment)")
    public void testProdFamilyHealthQuoteSmoke() {
        String nationalId = TestConfig.nationalId();
        System.out.println("=== [PROD SMOKE] Family Health Quote (ID=" + nationalId + ", Phone=" + TestConfig.phone() + ") ===");

        HomeScreen homeScreen = new HomeScreen();
        homeScreen.clickFamilyHealthProduct();

        FamilyHealthScreen familyScreen = new FamilyHealthScreen();
        familyScreen.clickInsureNowIfPresent();

        PerformanceBenchmark.startStage("Prod_FamilyHealth_Quote");
        familyScreen.fillSponsorDetails(nationalId, TestConfig.phone(), TestDataBuilder.generateUniqueEmail());
        familyScreen.selectSponsorDob();
        familyScreen.acceptPrivacyNotice();
        familyScreen.clickNext();

        OtpModal otpModal = new OtpModal();
        otpModal.enterOtp(TestConfig.otp());

        familyScreen.clickProceedToQuote();
        familyScreen.answerAllDeclarationQuestions(false);
        familyScreen.clickDeclarationProceed();
        if (BasePage.uatElmDependentBlocked) {
            throw new SkipException("PROD Family Health blocked by Elm dependent eligibility check for test ID.");
        }
        familyScreen.waitForPlanSelectionScreen();
        PerformanceBenchmark.stopStage("Prod_FamilyHealth_Quote", PerformanceBenchmark.SLA_QUOTE_RATING);
        System.out.println("[PASS] PROD Family Health Quote loaded cleanly (stopped safely before Checkout/Payment).");
    }
}
