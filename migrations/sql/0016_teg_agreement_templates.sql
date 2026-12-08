-- =============================================================================
-- TEG CRM - TEG's agreement templates (revision 0016), received 8 Dec 2026. Data only.
-- Source: docs/B2B Section/TEG B2B Collaborator Agreement.docx and
--         docs/B2B Section/TEG Submission Agent Agreement.docx (text taken verbatim;
-- the blanks for the date and the partner become {date}, {legal_name}, {address}).
-- Each becomes the next version of its template; the placeholder version is retired.
-- Agreements already generated keep the version they used.
-- =============================================================================

UPDATE agreement_templates SET is_active = false WHERE engagement_type = 'b2b_collaborator';
INSERT INTO agreement_templates (organization_id, engagement_type, version, title, clauses, is_active)
SELECT o.id, 'b2b_collaborator',
       COALESCE((SELECT max(t.version) FROM agreement_templates t
                 WHERE t.organization_id = o.id AND t.engagement_type = 'b2b_collaborator'), 0) + 1,
       'B2B COLLABORATOR AGREEMENT', $tmpl$[
 {
  "heading": "",
  "applies": "company",
  "text": "THIS AGREEMENT is made and entered into on {date}, by and between:\n\nTEG Group (T E G Management Consultancy Co. LLC), a company incorporated and existing under the laws of the United Arab Emirates, with its principal office located at Office 2405, Prime Tower, Business Bay, Dubai, UAE (hereinafter referred to as the “Principal”),\n\nAND\n\n{legal_name}, a company with its principal office located at {address} (hereinafter referred to as the “Collaborator”).\n\nThe Principal and the Collaborator are hereinafter individually referred to as a “Party” and collectively as the “Parties.”"
 },
 {
  "heading": "",
  "applies": "individual",
  "text": "THIS AGREEMENT is made and entered into on {date}, by and between:\n\nTEG Group (T E G Management Consultancy Co. LLC), a company incorporated and existing under the laws of the United Arab Emirates, with its principal office located at Office 2405, Prime Tower, Business Bay, Dubai, UAE (hereinafter referred to as the “Principal”),\n\nAND\n\n{legal_name}, an individual residing at {address} (hereinafter referred to as the “Collaborator”).\n\nThe Principal and the Collaborator are hereinafter individually referred to as a “Party” and collectively as the “Parties.”"
 },
 {
  "heading": "RECITALS",
  "applies": "always",
  "text": "WHEREAS, the Principal has existing relationships with various companies, including authorized agents, real estate developers, brokers, and licensed legal entities authorized by competent authorities to process applications for Citizenship and Residency by Investment Programs;\n\nWHEREAS, the Collaborator wishes to promote and market such programs to prospective clients, introduce such clients to the Principal, and work jointly with the Principal to close and onboard them;\n\nNOW, THEREFORE, in consideration of the mutual covenants contained herein, the sufficiency of which is hereby acknowledged, the Parties agree as follows:"
 },
 {
  "heading": "1. ENGAGEMENT",
  "applies": "always",
  "text": "The Collaborator hereby agrees to promote the services offered by the Principal, to refer prospective clients to the Principal, and to work jointly with the Principal in advising, closing, and onboarding such clients. The Principal, at its sole discretion, may choose to provide services to such referred clients, subject to the terms and conditions of this Agreement. Unless otherwise agreed in writing, each client closed under this Agreement shall sign an individual service contract with, and make payment directly to, the Principal."
 },
 {
  "heading": "2. PARTIES’ UNDERTAKINGS",
  "applies": "always",
  "text": ""
 },
 {
  "heading": "2.1 Program Information",
  "applies": "always",
  "text": "The Principal shall make available to the Collaborator relevant program materials and general pricing information, which the Collaborator may use solely for promotional and referral purposes. All such materials remain the exclusive property of the Principal."
 },
 {
  "heading": "2.2 Referral Registration",
  "applies": "always",
  "text": "The Collaborator shall register prospective client referrals via partner portal. The Principal reserves the exclusive right to accept or reject any referral. A referral shall be deemed valid only if the client has not previously engaged, contacted, or been introduced to the Principal through any other source. In case of prior contact, the Principal shall notify the Collaborator and shall have no further obligation to the Collaborator in respect of that client."
 },
 {
  "heading": "2.3 Joint Client Contact",
  "applies": "always",
  "text": "By registering a referral, the Collaborator authorizes the Principal, once the referral is accepted, to communicate with the referred client for the purposes of consultation, closing, onboarding, and processing. Until the client signs a contract with the Principal, the Principal shall coordinate such communication with the Collaborator and keep the Collaborator informed. Notwithstanding this, if the Collaborator becomes unresponsive or delays the client’s progress, the Principal may, after written notice to the Collaborator, proceed with the client directly to ensure the integrity and timeline of the application process."
 },
 {
  "heading": "2.4 Promotion and Conduct",
  "applies": "always",
  "text": "The Collaborator shall promote the Principal’s programs in a professional and ethical manner and shall not make any representations, promises, or warranties on behalf of the Principal without prior written approval. The Principal shall not be liable for any loss, damage, or claim arising from any misrepresentation or negligence by the Collaborator."
 },
 {
  "heading": "2.5 Relationship of the Parties",
  "applies": "always",
  "text": "Nothing in this Agreement shall be construed to create a partnership, agency, joint venture, or employment relationship between the Parties. The Collaborator acts strictly as an independent contractor."
 },
 {
  "heading": "3. SCOPE OF SERVICES",
  "applies": "always",
  "text": "In relation to referred clients whose referrals are valid and accepted by the Principal in writing (including through the partner portal), the Principal agrees to provide the services set forth in Section 5, and the Collaborator agrees to perform the obligations set forth in Section 6. The Parties shall work together to close each such client, with the Principal leading program advice, documentation, and application processing."
 },
 {
  "heading": "4. SERVICE STANDARDS",
  "applies": "always",
  "text": "The Principal shall use commercially reasonable efforts to provide services in a timely and professional manner, consistent with prevailing industry practices. However, the Principal makes no guarantees as to application outcomes, processing times, or decisions by third-party authorities."
 },
 {
  "heading": "5. PRINCIPAL’S OBLIGATIONS AND SERVICES",
  "applies": "always",
  "text": "The Principal’s obligations shall include:\na. Conducting an initial feasibility analysis of the referred client’s profile;\nb. Carrying out internal research and program matching;\nc. Participating with the Collaborator in consultations, meetings, and calls with the client, and answering program-related queries;\nd. Preparing proposals, quotations, and the client’s service contract, and supporting the Collaborator in negotiating with and closing the client;\ne. Onboarding the client, including providing document checklists and guiding the client through document collection;\nf. Managing the application process, including document review, preparation, and submission;\ng. Communicating with Citizenship/Residency Units and real estate developers as necessary;\nh. Keeping the Collaborator updated on the progress of the client’s application until its conclusion.\n\nThe Principal shall have final discretion regarding application acceptance, processing timelines, and third-party communication."
 },
 {
  "heading": "6. COLLABORATOR’S OBLIGATIONS",
  "applies": "always",
  "text": "The Collaborator agrees to:\na. Pre-screen and qualify clients prior to referral to the best of the Collaborator’s knowledge;\nb. Submit referrals only through approved partner portal;\nc. Introduce the client to the Principal, participate in client consultations and follow-ups, and actively work with the Principal to close the client;\nd. Ensure that clients understand the nature of the services offered by the Principal and the limitations thereof;\ne. Quote only pricing approved by the Principal and avoid making any binding or legal commitments on behalf of the Principal;\nf. Assist the Principal in obtaining client information and documentation in a timely manner, and ensure that any information or documentation it provides is complete and accurate to the best of its knowledge;\ng. Cooperate fully with the Principal in any follow-up required for client closing and processing, including client payments;\nh. Acknowledge that any failure, negligence, or delay on the part of the Collaborator which materially contributes to the rejection or failure of the client’s application may subject the Collaborator to a penalty. The Principal reserves the right to deduct up to 100% of any unpaid referral fee or require reimbursement of previously paid referral fees in such instances.\n\nThe Collaborator shall bear full responsibility for any reputational or financial damage resulting from inaccurate representations or false submissions."
 },
 {
  "heading": "7. PRICING, REFERRAL FEES, COMMISSION AND PAYMENT TERMS",
  "applies": "always",
  "text": "The pricing, referral, and commission structure applicable to this Agreement is set out in Annex 1, which shall be attached to this Agreement at the time of signing and forms an integral part of it. In this Agreement, “referral fee” means any referral fee or commission payable to the Collaborator under Annex 1. If there is any inconsistency between this Agreement and Annex 1 as to rates or amounts, Annex 1 shall prevail."
 },
 {
  "heading": "7.1 Eligibility for Payment",
  "applies": "always",
  "text": "The Collaborator shall only be entitled to a referral fee upon successful payment from the referred client, and only to the extent that such payments are actually received and cleared by the Principal."
 },
 {
  "heading": "7.2 Installment Payments",
  "applies": "always",
  "text": "Referral fees are due only on payments actually received and cleared by the Principal. If the client pays in installments, the referral fee shall be paid to the Collaborator in the same number of installments, each corresponding to the respective client installment. A referral fee installment becomes due only once the corresponding installment has been received in full. By way of example, if only 50% of the first installment has been paid, no referral fee is due until the first installment is paid in full."
 },
 {
  "heading": "7.3 Refunds and Reversals",
  "applies": "always",
  "text": "If the Principal issues a refund to the client for any reason mentioned in client’s individual contract, the Collaborator shall immediately return any portion of the referral fee already received, corresponding to the refunded amount."
 },
 {
  "heading": "7.4 Modifications to Fee Structure",
  "applies": "always",
  "text": "The Principal may amend the pricing, referral, and commission structure at its sole discretion by issuing a revised Annex 1 upon written notice to the Collaborator. Any new structure shall apply to referrals made after the effective date of the change."
 },
 {
  "heading": "7.5 Payment Method and Timeline",
  "applies": "always",
  "text": "Referral fees shall be paid to the Collaborator via cheque or bank transfer, within fifteen (15) business days following the receipt in full of the corresponding payment or installment from the client. Collaborator remains responsible for all transaction related cost and exchange rate different. No referral fee shall be payable on any payment or installment that is refunded, reversed, or remains incomplete.\n\nAll government, due diligence, and other official fees, and the timelines for their payment, are set by the respective government or authority for each program. They cannot be changed, waived, or deferred by either Party, and in most programs must be paid before submission. Notwithstanding Annex 1 and Section 7.4, any change made by the respective government or authority shall apply from the date it takes effect, including to pending applications. The Principal shall not be liable for any delay or rejection resulting from late payment of such fees."
 },
 {
  "heading": "8. CONFIDENTIALITY AND NON-DISCLOSURE",
  "applies": "always",
  "text": "The Collaborator shall maintain strict confidentiality regarding all proprietary information, including but not limited to pricing, commission structures, and client data. This confidentiality obligation shall not apply to publicly available marketing materials, brochures, or program guides that the Principal has expressly shared with the Collaborator for distribution or promotion purposes. The Collaborator shall not share, publish, or use confidential information for any purpose other than what is necessary to fulfill its obligations under this Agreement."
 },
 {
  "heading": "9. TERM AND TERMINATION",
  "applies": "always",
  "text": "This Agreement shall remain in effect unless terminated in accordance with this Section. The Principal may terminate this Agreement at any time with immediate effect in the event of a breach, misconduct, or misuse of representation by the Collaborator. Either Party may terminate this Agreement with thirty (30) days’ written notice without cause.\n\nUpon termination, the Collaborator shall cease all promotional activities and shall not be entitled to any further compensation except for referral fees already accrued and due as of the termination date."
 },
 {
  "heading": "10. GOVERNING LAW AND DISPUTE RESOLUTION",
  "applies": "always",
  "text": "This Agreement shall be governed by and construed in accordance with the laws of the United Arab Emirates, as applied in the Emirate of Dubai. Any disputes arising out of or in connection with this Agreement shall be submitted to the exclusive jurisdiction of the Dubai Courts."
 },
 {
  "heading": "",
  "applies": "always",
  "text": "IN WITNESS WHEREOF, the Parties have executed this Agreement through their duly authorized representatives as of the date first written above."
 }
]$tmpl$::jsonb, true
FROM organizations o;

UPDATE agreement_templates SET is_active = false WHERE engagement_type = 'submission_agent';
INSERT INTO agreement_templates (organization_id, engagement_type, version, title, clauses, is_active)
SELECT o.id, 'submission_agent',
       COALESCE((SELECT max(t.version) FROM agreement_templates t
                 WHERE t.organization_id = o.id AND t.engagement_type = 'submission_agent'), 0) + 1,
       'SUBMISSION AGENT AGREEMENT', $tmpl$[
 {
  "heading": "",
  "applies": "company",
  "text": "THIS AGREEMENT is made and entered into on {date}, by and between:\n\nTEG Group (T E G Management Consultancy Co. LLC), a company incorporated and existing under the laws of the United Arab Emirates, with its principal office located at Office 2405, Prime Tower, Business Bay, Dubai, UAE (hereinafter referred to as the “Principal”),\n\nAND\n\n{legal_name}, a company with its principal office located at {address} (hereinafter referred to as the “Partner”).\n\nThe Principal and the Partner are hereinafter individually referred to as a “Party” and collectively as the “Parties.”"
 },
 {
  "heading": "",
  "applies": "individual",
  "text": "THIS AGREEMENT is made and entered into on {date}, by and between:\n\nTEG Group (T E G Management Consultancy Co. LLC), a company incorporated and existing under the laws of the United Arab Emirates, with its principal office located at Office 2405, Prime Tower, Business Bay, Dubai, UAE (hereinafter referred to as the “Principal”),\n\nAND\n\n{legal_name}, an individual residing at {address} (hereinafter referred to as the “Partner”).\n\nThe Principal and the Partner are hereinafter individually referred to as a “Party” and collectively as the “Parties.”"
 },
 {
  "heading": "RECITALS",
  "applies": "always",
  "text": "WHEREAS, the Principal has existing relationships with various companies, including authorized agents, real estate developers, brokers, and licensed legal entities authorized by competent authorities to process applications for Citizenship and Residency by Investment Programs;\n\nWHEREAS, the Partner has clients who have already engaged and signed with the Partner for such programs (each a “Client”), and wishes to appoint the Principal as its submission agent to process such Clients’ applications with the relevant authorities, with the Partner assisting with documentation;\n\nNOW, THEREFORE, in consideration of the mutual covenants contained herein, the sufficiency of which is hereby acknowledged, the Parties agree as follows:"
 },
 {
  "heading": "1. ENGAGEMENT",
  "applies": "always",
  "text": "The Partner hereby appoints the Principal, on a case-by-case basis, as submission agent for Clients who have already signed with the Partner. The Principal, at its sole discretion, may choose to accept and process such Clients’ applications with the relevant authorities, directly or through its network of authorized agents and licensed entities, subject to the terms and conditions of this Agreement. The Client’s service contract remains solely between the Client and the Partner, and nothing in this Agreement creates a contractual relationship between the Client and the Principal."
 },
 {
  "heading": "2. PARTIES’ UNDERTAKINGS",
  "applies": "always",
  "text": ""
 },
 {
  "heading": "2.1 Program Information",
  "applies": "always",
  "text": "The Principal shall make available to the Partner relevant program requirements, document checklists, forms, and pricing information, which the Partner may use solely for advising its Clients and preparing their applications. All such materials remain the exclusive property of the Principal."
 },
 {
  "heading": "2.2 Case Registration",
  "applies": "always",
  "text": "The Partner shall register each Client via partner portal and confirm that the Client has signed with the Partner and has consented in writing to the sharing of their information and documents with the Principal and the relevant authorities. The Principal reserves the exclusive right to accept or reject any case. A case shall be deemed valid only if the Client has not previously engaged, contacted, or been introduced to the Principal through any other source. In case of prior contact, the Principal shall notify the Partner and shall have no further obligation to the Partner in respect of that Client."
 },
 {
  "heading": "2.3 Client Contact Restriction",
  "applies": "always",
  "text": "The Partner shall be the sole point of contact for the Client. The Principal agrees not to directly contact any Client unless and until the Partner provides prior written authorization, except where direct contact is required by law or by the relevant authority. Notwithstanding this, if the Partner becomes unresponsive or delays the Client’s progress, the Principal may, after written notice to the Partner, contact the Client directly to ensure the integrity and timeline of the application process."
 },
 {
  "heading": "2.4 Representations and Conduct",
  "applies": "always",
  "text": "The Partner shall advise its Clients on the relevant programs in a professional and ethical manner and shall not make any representations, promises, or warranties on behalf of the Principal without prior written approval. The Principal shall not be liable for any loss, damage, or claim arising from any misrepresentation or negligence by the Partner, or from the Partner’s contract with the Client."
 },
 {
  "heading": "2.5 Relationship of the Parties",
  "applies": "always",
  "text": "Nothing in this Agreement shall be construed to create a partnership, joint venture, or employment relationship between the Parties. The Parties act strictly as independent contractors. The Principal’s role as submission agent is limited to the services set forth in Section 5, and the Partner has no authority to bind the Principal."
 },
 {
  "heading": "3. SCOPE OF SERVICES",
  "applies": "always",
  "text": "In relation to Clients whose cases are valid and accepted by the Principal in writing (including through the partner portal), the Principal agrees to provide the processing services set forth in Section 5, and the Partner agrees to perform the obligations set forth in Section 6. The Principal’s services do not include sales, client acquisition, or closing."
 },
 {
  "heading": "4. SERVICE STANDARDS",
  "applies": "always",
  "text": "The Principal shall use commercially reasonable efforts to provide services in a timely and professional manner, consistent with prevailing industry practices. However, the Principal makes no guarantees as to application outcomes, processing times, or decisions by third-party authorities."
 },
 {
  "heading": "5. PRINCIPAL’S OBLIGATIONS AND SERVICES",
  "applies": "always",
  "text": "The Principal’s obligations shall include:\na. Conducting an initial review of the Client’s profile and file for eligibility under the program selected;\nb. Providing the Partner with the applicable document checklists, forms, and submission requirements;\nc. Reviewing the documentation provided by the Partner and notifying the Partner of any deficiencies;\nd. Submitting the application to, and processing it with, the relevant authorities;\ne. Communicating with Citizenship/Residency Units, other relevant authorities, and, where applicable, real estate developers;\nf. Keeping the Partner updated on application status and relaying requests and decisions from the relevant authorities.\n\nThe Principal shall have final discretion regarding case acceptance, readiness of an application for submission, processing timelines, and third-party communication."
 },
 {
  "heading": "6. PARTNER’S OBLIGATIONS",
  "applies": "always",
  "text": "The Partner agrees to:\na. Register only Clients who have signed with the Partner, and pre-screen and qualify them, including identity and source-of-funds checks, to the best of the Partner’s knowledge;\nb. Submit cases and documentation only through approved communication channels;\nc. Ensure that Clients understand the Principal’s role as submission agent and the limitations thereof;\nd. Avoid making any binding or legal commitments on behalf of the Principal;\ne. Collect, prepare, and submit all required Client documentation, including any translations, notarization, or legalization required, and ensure that it is complete, accurate, authentic, and submitted in a timely manner;\nf. Manage all Client communication and collection of payments from the Client, and respond promptly to any request from the Principal or the relevant authorities;\ng. Cooperate fully with the Principal in any follow-up required for Client processing;\nh. Acknowledge that any failure, negligence, or delay on the part of the Partner which materially contributes to the rejection or failure of the Client’s application may subject the Partner to a penalty. The Principal reserves the right to deduct up to 100% of any unpaid referral fee or require reimbursement of previously paid referral fees in such instances, and the service fees under Annex 1 shall remain payable.\n\nThe Partner shall bear full responsibility for any reputational or financial damage resulting from inaccurate representations or false submissions, and for any claim by a Client arising from the Partner’s contract with that Client."
 },
 {
  "heading": "7. PRICING, REFERRAL FEES, COMMISSION AND PAYMENT TERMS",
  "applies": "always",
  "text": "The pricing, referral, and commission structure applicable to this Agreement is set out in Annex 1, which shall be attached to this Agreement at the time of signing and forms an integral part of it. In this Agreement, “service fees” means the fees payable to the Principal under Annex 1, and “referral fee” means any referral fee or commission payable to the Partner under Annex 1. If there is any inconsistency between this Agreement and Annex 1 as to rates or amounts, Annex 1 shall prevail."
 },
 {
  "heading": "7.1 Service Fees and Eligibility for Referral Fee",
  "applies": "always",
  "text": "The Partner shall pay the Principal the service fees set out in Annex 1 for each accepted case, whether or not the Partner has been paid by the Client. Where Annex 1 provides for a referral fee, the Partner shall only be entitled to it to the extent that the corresponding payments are actually received and cleared by the Principal."
 },
 {
  "heading": "7.2 Installment Payments",
  "applies": "always",
  "text": "Where Annex 1 allows the Partner to pay service fees in installments, each installment shall be paid on the due date or milestone stated in it, and the Principal may suspend work on a case while any amount due remains unpaid. Referral fees are due only on payments actually received and cleared by the Principal. If the Partner pays in installments, the referral fee shall be paid to the Partner in the same number of installments, each corresponding to the respective service fee installment. A referral fee installment becomes due only once the corresponding installment has been received in full. By way of example, if only 50% of the first installment has been paid, no referral fee is due until the first installment is paid in full."
 },
 {
  "heading": "7.3 Refunds and Reversals",
  "applies": "always",
  "text": "Service fees paid to the Principal are refundable only to the extent stated in Annex 1. The Partner shall be solely responsible for any refund due to the Client under the Partner’s contract with the Client. If the Principal issues a refund, the Partner shall immediately return any portion of the referral fee already received, corresponding to the refunded amount."
 },
 {
  "heading": "7.4 Modifications to Fee Structure",
  "applies": "always",
  "text": "The Principal may amend the pricing, referral, and commission structure at its sole discretion by issuing a revised Annex 1 upon written notice to the Partner. Any new structure shall apply to cases registered after the effective date of the change."
 },
 {
  "heading": "7.5 Payment Method and Timeline",
  "applies": "always",
  "text": "Payments to the Principal shall be made by the Partner in accordance with Annex 1. Any referral fee shall be paid to the Partner via cheque or bank transfer, within fifteen (15) business days following the Principal’s receipt in full of the corresponding payment or installment. Partner remains responsible for all transaction related cost and exchange rate different. No referral fee shall be payable on any payment or installment that is refunded, reversed, or remains incomplete.\n\nAll government, due diligence, and other official fees, and the timelines for their payment, are set by the respective government or authority for each program. They cannot be changed, waived, or deferred by either Party, and in most programs must be paid before submission. Notwithstanding Annex 1 and Section 7.4, any change made by the respective government or authority shall apply from the date it takes effect, including to pending applications. The Principal shall not be liable for any delay or rejection resulting from late payment of such fees."
 },
 {
  "heading": "8. CONFIDENTIALITY AND NON-DISCLOSURE",
  "applies": "always",
  "text": "The Partner shall maintain strict confidentiality regarding all proprietary information, including but not limited to pricing, commission structures, and client data. This confidentiality obligation shall not apply to publicly available marketing materials, brochures, or program guides that the Principal has expressly shared with the Partner for distribution or promotion purposes. The Partner shall not share, publish, or use confidential information for any purpose other than what is necessary to fulfill its obligations under this Agreement.\n\nThe Principal shall keep Client information and documents provided by the Partner confidential and shall use and disclose them only as necessary to process the application or as required by law."
 },
 {
  "heading": "9. TERM AND TERMINATION",
  "applies": "always",
  "text": "This Agreement shall remain in effect unless terminated in accordance with this Section. The Principal may terminate this Agreement at any time with immediate effect in the event of a breach, misconduct, or misuse of representation by the Partner. Either Party may terminate this Agreement with thirty (30) days’ written notice without cause.\n\nUpon termination, the Partner shall cease registering new cases and shall not be entitled to any further compensation except for referral fees already accrued and due as of the termination date. All service fees accrued as of that date shall remain payable. Unless termination is due to the Partner’s breach, the Principal shall continue processing cases already accepted, subject to payment of the applicable fees and the Partner’s continued performance of Section 6."
 },
 {
  "heading": "10. GOVERNING LAW AND DISPUTE RESOLUTION",
  "applies": "always",
  "text": "This Agreement shall be governed by and construed in accordance with the laws of the United Arab Emirates, as applied in the Emirate of Dubai. Any disputes arising out of or in connection with this Agreement shall be submitted to the exclusive jurisdiction of the Dubai Courts."
 },
 {
  "heading": "",
  "applies": "always",
  "text": "IN WITNESS WHEREOF, the Parties have executed this Agreement through their duly authorized representatives as of the date first written above."
 }
]$tmpl$::jsonb, true
FROM organizations o;
