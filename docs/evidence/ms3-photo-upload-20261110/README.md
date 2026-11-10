# Chrome photo upload acceptance

The repaired page was exercised in Chrome against the local goal API and the real `resnet18-layer4-gray-v1` Vision model. The marketplace listings were fixtures. Each file was selected through the page's **Upload** control and submitted with **Check screen photo**.

| File | Size in bytes | Result |
|---|---:|---|
| [PNG](png.png) | 2,271,554 | `crack` |
| [JPG](jpg.png) | 1,803,044 | `crack` |
| [JPEG](jpeg.png) | 8,516 | `no_crack` |
| [JPEG at the limit](exact-limit.png) | 4,194,304 | `no_crack` |
| [JPEG one byte over](over-limit.png) | 4,194,305 | Upload stopped with the size message |

The evidence attachment accepted the JPEG and rendered its preview. Direct oversized requests to both Agent API photo endpoints returned HTTP 422. The [verification receipt](verification.json) includes the model version, timestamps and real inference status codes.
