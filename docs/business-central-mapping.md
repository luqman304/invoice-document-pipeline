# Field table for Dynamics 365 Business Central

Every approved invoice has a *Business Central format* link. It returns the request body for the standard API v2.0:

`POST /v2.0/{environment}/api/v2.0/companies({companyId})/purchaseInvoices?$expand=purchaseInvoiceLines`

| Invoice field | Business Central field | Notes |
|---|---|---|
| Supplier | `vendorNumber` | From the Suppliers page. The vendor must exist in Business Central. |
| Invoice number | `vendorInvoiceNumber` | First 35 characters |
| Invoice date | `invoiceDate`, `postingDate` | Change the posting date if the month is closed |
| Due date | `dueDate` | Left out if not printed. Business Central then uses the vendor's terms. |
| Currency | `currencyCode` | Left out for the company's own currency, assumed to be EUR |
| Line text | `purchaseInvoiceLines.description` | First 100 characters |
| Expense account | `lineType` = Account, `lineObjectNumber` | From the Suppliers page |
| Quantity, unit price | `quantity`, `unitCost` | If one is missing: quantity 1 and the line amount |
| VAT rate | `taxCode` | `VAT20`, `VAT5.5` and so on. Must match the client's VAT product groups. |
| Net, VAT, gross | none | Read-only in Business Central, which calculates them. Compare after import. |
| Payment terms, IBAN | none | Kept on the vendor card |

The invoice arrives as a draft. Posting it is a separate step and stays with the accountant.

Sources: Microsoft's reference pages for
[purchaseInvoice](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/api-reference/v2.0/resources/dynamics_purchaseinvoice) and
[purchaseInvoiceLine](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/api-reference/v2.0/resources/dynamics_purchaseinvoiceline).
Not tried against a live company.
